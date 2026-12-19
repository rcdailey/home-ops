# /// script
# requires-python = ">=3.13"
# dependencies = ["PyYAML==6.0.4", "websockets==17.4"]
# ///
"""Nightly gather of split TV shows, anime, and movies on Nezuko through the Unbalanced plugin.

Each run works through a queue of items (show or movie folders) that sit on two or more array disks
and gathers them one at a time onto a single disk with Unbalanced, until the window ends. The rules
for order and target disks are in docs/runbooks/unbalanced-gather.md. The state file keeps each
item's saved target, so an interrupted gather resumes to the same disk on the next run.

Every decision is logged as one JSON line with an `event` field; the runbook lists the events.
"""

import http.cookiejar
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from datetime import time as dtime
from pathlib import Path
from typing import Any

import yaml
from websockets.exceptions import WebSocketException
from websockets.sync.client import connect
from websockets.typing import Origin

HOURS_PER_YEAR = 8766
# Age groups by power-on years: under 3, 3 to 6, over 6. Younger groups are preferred as targets.
AGE_GROUP_LIMITS = (3, 6)
GROUP_RANK = {"airing": 0, "ended": 1, "movie": 2}
# (instance, environment prefix); Sonarr instances list series, Radarr instances list movies.
INSTANCES = (
    ("sonarr", "SONARR"),
    ("sonarr-anime", "SONARR_ANIME"),
    ("radarr", "RADARR"),
    ("radarr-4k", "RADARR_4K"),
    ("radarr-anime", "RADARR_ANIME"),
)
UNITS = {"K": 1024, "M": 1024**2, "G": 1024**3, "T": 1024**4}
# Unbalanced's state.status while no plan or move is running.
IDLE = 0
# Unbalanced's command statuses in an operation's history.
COMMAND_FLAGGED = 2
COMMAND_STOPPED = 3
STOPPED_BY_USER = "stopped by the user"
# Polls that may see Unbalanced idle after a move command before the move counts as not started.
MOVE_START_POLLS = 10
# rsync deletes an interrupted file instead of leaving it truncated on the target, where Unraid's
# shared folder could show it instead of the intact source.
NO_PARTIAL = "--no-partial"


class RunFailed(Exception):
    """An error that ends the run; logged as run_failed."""


# Events that need attention; the cluster's log alerts match these.
LEVELS = {"run_failed": "error", "item_manual": "warn", "rsync_args_updated": "warn"}


def log(event: str, **fields: Any) -> None:
    record = {
        "time": datetime.now(UTC).isoformat(timespec="seconds"),
        "level": LEVELS.get(event, "info"),
        "event": event,
        **fields,
    }
    print(json.dumps(record), flush=True)


def parse_size(value: str) -> int:
    value = value.strip().upper()
    if value[-1] in UNITS:
        return int(float(value[:-1]) * UNITS[value[-1]])
    return int(value)


@dataclass(frozen=True)
class Config:
    unbalanced_url: str
    username: str
    password: str
    expected_version: str
    window_end: datetime
    min_free: int
    min_free_airing: int
    dry_run: bool
    disk_ages: Path
    state_file: Path
    poll_seconds: float
    catalogs: tuple[tuple[str, str, str], ...]

    @classmethod
    def from_env(cls) -> "Config":
        env = os.environ
        end = dtime.fromisoformat(env.get("WINDOW_END", "04:00"))
        catalogs = tuple(
            (name, env[f"{prefix}_URL"].rstrip("/"), env[f"{prefix}_API_KEY"])
            for name, prefix in INSTANCES
            if env.get(f"{prefix}_URL")
        )
        return cls(
            unbalanced_url=env["UNBALANCED_URL"].rstrip("/"),
            username=env.get("UNBALANCED_USERNAME", "admin"),
            password=env["UNBALANCED_PASSWORD"],
            expected_version=env["EXPECTED_UNBALANCED_VERSION"],
            window_end=datetime.combine(date.today(), end).astimezone(),
            min_free=parse_size(env.get("MIN_FREE", "1T")),
            min_free_airing=parse_size(env.get("MIN_FREE_AIRING", "3T")),
            dry_run=env.get("DRY_RUN", "true").lower() != "false",
            disk_ages=Path(env["DISK_AGES"]),
            state_file=Path(env["STATE_FILE"]),
            poll_seconds=float(env.get("POLL_SECONDS", "10")),
            catalogs=catalogs,
        )

    def window_left(self) -> float:
        return (self.window_end - datetime.now().astimezone()).total_seconds()


class Unbalanced:
    """Client for the Unbalanced web API: REST under /api, commands over the /ws websocket.

    Unbalanced keeps one websocket at a time and drops the older one when the web page connects, so
    each command opens its own connection and progress is read through REST.
    """

    def __init__(self, base_url: str, username: str, password: str) -> None:
        self.base = base_url
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar)
        )
        self.csrf = ""
        login = self.call(
            "POST", "/auth/login", {"username": username, "password": password}
        )
        self.csrf = login["csrfToken"]

    def call(self, method: str, path: str, body: Any = None) -> Any:
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(
            f"{self.base}/api{path}", data=data, method=method
        )
        request.add_header("Content-Type", "application/json")
        if self.csrf:
            request.add_header("X-CSRF-Token", self.csrf)
        with self.opener.open(request, timeout=60) as response:
            return json.load(response)

    def command(self, topic: str, payload: Any = None) -> None:
        url = (
            self.base.replace("http", "ws", 1)
            + "/ws?csrf="
            + urllib.parse.quote(self.csrf)
        )
        cookie = "; ".join(f"{c.name}={c.value}" for c in self.jar)
        with connect(
            url, origin=Origin(self.base), additional_headers={"Cookie": cookie}
        ) as socket:
            socket.send(json.dumps({"topic": topic, "payload": payload}))

    def locate(self, folder: str) -> list[str]:
        return self.call("GET", "/locate/" + urllib.parse.quote(folder, safe=""))

    def status(self) -> int:
        return self.call("GET", "/state")["status"]

    def plan(
        self, folder: str, window_end: datetime, poll: float
    ) -> dict[str, Any] | None:
        """Plans a gather of one folder; None when the window ended first (the plan is stopped).

        A plan lists, for every disk that could hold the whole folder, the pieces it would receive
        (`bin`) and its free space afterwards (`plannedFree`).
        """
        known = {plan["id"] for plan in self.call("GET", "/plans")}
        self.command("gather:plan:start", {"selected": [folder]})
        while True:
            time.sleep(poll)
            # Read the status before the plans: a plan that ends in between is still listed.
            idle = self.status() == IDLE
            for plan in self.call("GET", "/plans"):
                chosen = plan["plan"]["chosenFolders"]
                if plan["id"] not in known and chosen == [folder]:
                    return plan
            if idle:
                raise RunFailed(f"Unbalanced did not plan {folder}; see its log")
            if datetime.now().astimezone() >= window_end:
                self.command("stop")
                self.wait_idle(poll)
                return None

    def move(
        self, plan_id: str, target: str, window_end: datetime, poll: float
    ) -> tuple[dict[str, Any], bool]:
        """Runs a planned gather to the target disk, stopping it at the window end.

        Returns the finished operation from Unbalanced's history, with each command's status, and
        whether the job stopped it.
        """
        known = set(self.call("GET", "/history")["order"])
        self.command("gather:move", {"planID": plan_id, "target": target})
        stopped = False
        idle_without_operation = 0
        while True:
            time.sleep(poll)
            idle = self.status() == IDLE
            history = self.call("GET", "/history")
            new = [entry for entry in history["order"] if entry not in known]
            if idle and new:
                return history["items"][new[0]], stopped
            if idle:
                idle_without_operation += 1
                if idle_without_operation >= MOVE_START_POLLS:
                    raise RunFailed(f"Unbalanced did not start the move to {target}")
            elif not stopped and datetime.now().astimezone() >= window_end:
                self.command("stop")
                stopped = True

    def finish(self, window_end: datetime, poll: float) -> None:
        """Waits for the running operation to end, stopping it at the window end."""
        stopped = False
        while self.status() != IDLE:
            if not stopped and datetime.now().astimezone() >= window_end:
                self.command("stop")
                stopped = True
            time.sleep(poll)

    def wait_idle(self, poll: float) -> None:
        while self.status() != IDLE:
            time.sleep(poll)


@dataclass
class Item:
    folder: str
    group: str
    size: int
    disks: int = 0
    state: str = "waiting"
    target: str | None = None
    reason: str | None = None
    attempts: int = 0
    updated: str = field(
        default_factory=lambda: datetime.now(UTC).isoformat(timespec="seconds")
    )

    def sort_key(self) -> tuple[int, int, int, str]:
        return (GROUP_RANK[self.group], -self.disks, -self.size, self.folder)


class State:
    """Persisted queue: every split item found, its saved target, and its progress."""

    def __init__(self, path: Path, persist: bool) -> None:
        self.path = path
        self.persist = persist
        raw = json.loads(path.read_text()) if path.exists() else {"items": {}}
        self.items = {folder: Item(**item) for folder, item in raw["items"].items()}

    def save(self) -> None:
        if not self.persist:
            return
        data = {"items": {folder: vars(item) for folder, item in self.items.items()}}
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(data, indent=1))
        temporary.replace(self.path)

    def update(self, item: Item, **changes: Any) -> None:
        for key, value in changes.items():
            setattr(item, key, value)
        item.updated = datetime.now(UTC).isoformat(timespec="seconds")
        self.save()

    def open_items(self) -> list[Item]:
        active = [
            item
            for item in self.items.values()
            if item.state in ("waiting", "in_progress")
        ]
        return sorted(
            active, key=lambda item: (item.state != "in_progress", item.sort_key())
        )

    def airing_targets(self) -> set[str]:
        return {
            item.target
            for item in self.items.values()
            if item.group == "airing"
            and item.target
            and item.state in ("in_progress", "done")
        }


def catalog(config: Config) -> Iterator[Item]:
    """Every library folder from Sonarr and Radarr, with its group and size."""
    for name, url, key in config.catalogs:
        is_sonarr = name.startswith("sonarr")
        endpoint = "series" if is_sonarr else "movie"
        request = urllib.request.Request(
            f"{url}/api/v3/{endpoint}", headers={"X-Api-Key": key}
        )
        with urllib.request.urlopen(request, timeout=120) as response:
            records = json.load(response)
        for record in records:
            folder = record["path"].lstrip("/")
            if is_sonarr:
                group = "airing" if record["status"] == "continuing" else "ended"
                size = record["statistics"]["sizeOnDisk"]
            else:
                if not record.get("hasFile"):
                    continue
                group, size = "movie", record["sizeOnDisk"]
            if size > 0:
                yield Item(folder=folder, group=group, size=size)


def build_queue(
    config: Config, client: Unbalanced, state: State, data_disks: set[str]
) -> None:
    """Adds every split item not already finished or on the manual list as waiting."""
    found = 0
    for item in sorted(catalog(config), key=Item.sort_key):
        known = state.items.get(item.folder)
        if known and known.state in ("manual", "in_progress"):
            continue
        disks = [disk for disk in client.locate(item.folder) if disk in data_disks]
        if len(disks) < 2:
            continue
        item.disks = len(disks)
        state.items[item.folder] = item
        found += 1
    state.save()
    log("queue_built", items=found)


@dataclass(frozen=True)
class DiskAges:
    """Power-on hours per disk serial, read on a known date; unknown serials count as new."""

    readings: dict[str, dict[str, Any]]

    @classmethod
    def load(cls, path: Path) -> "DiskAges":
        return cls(yaml.safe_load(path.read_text()) or {})

    def years(self, serial: str) -> float:
        reading = self.readings.get(serial)
        if not reading:
            return 0.0
        read = reading["read"]
        read_on = read if isinstance(read, date) else date.fromisoformat(read)
        elapsed = (date.today() - read_on).days * 24
        return (reading["power_on_hours"] + elapsed) / HOURS_PER_YEAR

    def group(self, serial: str) -> int:
        years = self.years(serial)
        return sum(years >= limit for limit in AGE_GROUP_LIMITS)


@dataclass(frozen=True)
class Candidate:
    path: str
    copy: int
    free_after: int
    minimum: int
    age_group: int


def candidates(
    plan: dict[str, Any],
    item: Item,
    disks: dict[str, dict[str, Any]],
    ages: DiskAges,
    config: Config,
    airing_targets: set[str],
    reserved: dict[str, int],
) -> list[Candidate]:
    """Data disks that can take the rest of the item, with the free space left afterwards."""
    found = []
    for path, vdisk in plan["plan"]["vdisks"].items():
        disk = disks.get(path)
        if disk is None or vdisk["bin"] is None:
            continue
        airing = item.group == "airing" or path in airing_targets
        found.append(
            Candidate(
                path=path,
                copy=vdisk["bin"]["size"],
                free_after=vdisk["plannedFree"] - reserved.get(path, 0),
                minimum=config.min_free_airing if airing else config.min_free,
                age_group=ages.group(disk["serial"]),
            )
        )
    return found


def choose(found: list[Candidate]) -> Candidate | None:
    """Youngest age group first, then least copying, then most free space afterwards."""
    qualified = [c for c in found if c.free_after >= c.minimum]
    if not qualified:
        return None
    return min(qualified, key=lambda c: (c.age_group, c.copy, -c.free_after))


class Run:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.client = Unbalanced(
            config.unbalanced_url, config.username, config.password
        )
        self.state = State(config.state_file, persist=not config.dry_run)
        self.ages = DiskAges.load(config.disk_ages)
        self.disks: dict[str, dict[str, Any]] = {}
        self.reserved: dict[str, int] = {}
        self.dry_run_airing: set[str] = set()

    def preconditions(self) -> bool:
        settings = self.client.call("GET", "/config")
        if settings["version"] != self.config.expected_version:
            raise RunFailed(
                f"Unbalanced is {settings['version']}, tested with {self.config.expected_version}"
            )
        if self.client.status() != IDLE:
            if self.config.dry_run:
                log("night_skipped", reason="unbalanced_busy")
                return False
            self.adopt_running_operation()
        if self.config.window_left() <= 0:
            log("night_skipped", reason="outside_window")
            return False
        storage = self.client.call("GET", "/storage")
        if storage["resync"]:
            log("night_skipped", reason="parity_check")
            return False
        if not self.config.dry_run and settings["dryRun"]:
            log("night_skipped", reason="unbalanced_dry_run")
            return False
        self.ensure_no_partial(settings["rsyncArgs"])
        self.disks = {d["path"]: d for d in storage["disks"] if d["type"] == "Data"}
        return True

    def adopt_running_operation(self) -> None:
        """Supervises an operation left running by an earlier run of the job, whose pod died.

        The job is Unbalanced's only client, so any running operation is the job's own. Its result
        needs no handling here: the item loop finds a finished item on its saved target, and resumes
        a stopped one there.
        """
        operation = self.client.call("GET", "/state")["operation"] or {}
        log(
            "operation_adopted",
            operation=operation.get("id"),
            kind=operation.get("opKind"),
        )
        self.client.finish(self.config.window_end, self.config.poll_seconds)

    def ensure_no_partial(self, rsync_args: list[str]) -> None:
        if NO_PARTIAL in rsync_args:
            return
        updated = [*rsync_args, NO_PARTIAL]
        if self.config.dry_run:
            log("rsync_args_missing", current=rsync_args, required=updated)
            return
        self.client.call("PUT", "/config/rsyncArgs", updated)
        log("rsync_args_updated", previous=rsync_args, current=updated)

    def airing_targets(self) -> set[str]:
        return self.state.airing_targets() | self.dry_run_airing

    def run(self) -> None:
        if not self.preconditions():
            return
        if not self.state.open_items():
            build_queue(
                self.config,
                self.client,
                self.state,
                {d["name"] for d in self.disks.values()},
            )
        for item in self.state.open_items():
            if self.config.window_left() <= 0:
                break
            if not self.process(item):
                break
        log("night_finished", open_items=len(self.state.open_items()))

    def data_disks_holding(self, item: Item) -> list[str] | None:
        """Data disk paths holding part of the item; None while a part is on a pool."""
        names = {disk["name"]: path for path, disk in self.disks.items()}
        located = self.client.locate(item.folder)
        if any(disk not in names for disk in located):
            return None
        return [names[disk] for disk in located]

    def manual(self, item: Item, reason: str, **details: Any) -> bool:
        self.state.update(item, state="manual", reason=reason)
        log(
            "item_manual",
            item=item.folder,
            reason=reason,
            target=item.target,
            **details,
        )
        return True

    def process(self, item: Item) -> bool:
        """Handles one item; False when the window ended."""
        holding = self.data_disks_holding(item)
        if holding is None:
            log("item_waiting", item=item.folder, reason="part_on_pool")
            return True
        if item.target and holding == [item.target]:
            self.state.update(item, state="done")
            log("item_done", item=item.folder, target=item.target)
            return True
        plan = self.client.plan(
            item.folder, self.config.window_end, self.config.poll_seconds
        )
        if plan is None:
            return False
        found = candidates(
            plan,
            item,
            self.disks,
            self.ages,
            self.config,
            self.airing_targets(),
            self.reserved,
        )
        target = self.saved_target(item, found) if item.target else choose(found)
        if target is None:
            return self.manual(item, "target_full" if item.target else "no_target")
        details = plan["plan"]
        log(
            "item_resumed" if item.target else "item_planned",
            item=item.folder,
            group=item.group,
            target=target.path,
            copy_bytes=target.copy,
            free_after=target.free_after,
            age_group=target.age_group,
            permission_warnings={
                key: details[key]
                for key in ("ownerIssue", "groupIssue", "folderIssue", "fileIssue")
            },
            dry_run=self.config.dry_run,
        )
        if self.config.dry_run:
            self.reserved[target.path] = self.reserved.get(target.path, 0) + target.copy
            if item.group == "airing":
                self.dry_run_airing.add(target.path)
            return True
        self.state.update(item, state="in_progress", target=target.path)
        return self.move(item, plan["id"])

    @staticmethod
    def saved_target(item: Item, found: list[Candidate]) -> Candidate | None:
        """The item's saved target if it still qualifies; a saved target is never replaced."""
        for candidate in found:
            if (
                candidate.path == item.target
                and candidate.free_after >= candidate.minimum
            ):
                return candidate
        return None

    def move(self, item: Item, plan_id: str) -> bool:
        assert item.target
        operation, stopped = self.client.move(
            plan_id, item.target, self.config.window_end, self.config.poll_seconds
        )
        commands = operation["commands"]
        if stopped and any(c["reason"] == STOPPED_BY_USER for c in commands):
            log("item_stopped", item=item.folder, target=item.target)
            return False
        flagged = [c["entry"] for c in commands if c["status"] == COMMAND_FLAGGED]
        if flagged:
            self.manual(item, "copy_flagged", entries=flagged)
            return not stopped
        failed = [
            {"entry": c["entry"], "reason": c["reason"]}
            for c in commands
            if c["status"] == COMMAND_STOPPED
        ]
        if failed:
            self.manual(item, "copy_failed", entries=failed)
            return not stopped
        if self.data_disks_holding(item) == [item.target]:
            self.state.update(item, state="done")
            log("item_done", item=item.folder, target=item.target)
            return not stopped
        # Something appeared outside the target during the move; retry once on the next pass.
        self.state.update(item, attempts=item.attempts + 1)
        if item.attempts >= 2:
            self.manual(item, "still_split")
        else:
            log("item_incomplete", item=item.folder, target=item.target)
        return not stopped


def main() -> None:
    try:
        config = Config.from_env()
        log(
            "night_started",
            dry_run=config.dry_run,
            window_end=config.window_end.isoformat(),
        )
        Run(config).run()
    except (RunFailed, OSError, KeyError, ValueError, WebSocketException) as error:
        log("run_failed", error=f"{type(error).__name__}: {error}")
        sys.exit(1)


if __name__ == "__main__":
    main()
