# /// script
# requires-python = ">=3.13"
# dependencies = ["pytest==9.2.0", "PyYAML==6.0.4", "websockets==17.4"]
# ///
"""Gather job tests against the real Unbalanced program on a fake array.

Each test seeds its own scenario through compose.yaml, runs the job with `docker compose run`, and
checks the job's log events and the files on the fake disks. Needs Docker.

    uv run tests/unbalanced-gather/test_gather.py [pytest arguments]
"""

import importlib.util
import json
import os
import subprocess
import sys
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

HERE = Path(__file__).parent
SCRIPT = HERE.parents[1] / "kubernetes/apps/storage/unbalanced-gather/config/gather.py"
PASSWORD = "mock-password-0123456789"
FAR_FUTURE = datetime.now().astimezone() + timedelta(days=1)


def load_gather() -> Any:
    spec = importlib.util.spec_from_file_location("gather", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


gather = load_gather()

Events = list[dict[str, Any]]


def disk(serial: str, free: float, hours: int | None = None) -> dict[str, Any]:
    return {"serial": serial, "free": free} | ({"hours": hours} if hours else {})


def series(folder: str, status: str, **parts: dict[str, float]) -> dict[str, Any]:
    instance = "sonarr-anime" if folder.startswith("media/anime/") else "sonarr"
    return {"folder": folder, "instance": instance, "status": status, "parts": parts}


def movie(folder: str, **parts: dict[str, float]) -> dict[str, Any]:
    return {"folder": folder, "instance": "radarr", "parts": parts}


def window_end(seconds: float) -> str:
    """WINDOW_END for the gather service, which runs with TZ=UTC."""
    return (datetime.now(UTC) + timedelta(seconds=seconds)).strftime("%H:%M:%S")


class Array:
    def __init__(self, directory: Path, scenario: dict[str, Any]) -> None:
        (directory / "test.yaml").write_text(yaml.safe_dump(scenario))
        self.env = os.environ | {"SCENARIOS_DIR": str(directory), "SCENARIO": "test"}

    def compose(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["docker", "compose", *args],
            cwd=HERE,
            env=self.env,
            capture_output=True,
            text=True,
            check=False,
        )

    def start(self) -> None:
        self.compose("down")
        subprocess.run(
            ["docker", "volume", "rm", "-f"]
            + ["unbalanced-gather_fixtures", "unbalanced-gather_state"],
            capture_output=True,
            check=True,
        )
        started = self.compose(
            "up", "--build", "--detach", "--wait", "unbalanced", "arr"
        )
        assert started.returncode == 0, started.stderr

    def run(self, **env: str) -> tuple[int, Events]:
        options = [f"--env={key}={value}" for key, value in env.items()]
        result = self.compose("run", "--rm", *options, "gather")
        events = [json.loads(line) for line in result.stdout.splitlines() if line]
        return result.returncode, events

    def start_job(self, **env: str) -> subprocess.Popen[str]:
        options = [f"--env={key}={value}" for key, value in env.items()]
        return subprocess.Popen(
            ["docker", "compose", "run", "--rm", *options, "gather"],
            cwd=HERE,
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )

    def kill_job_during_move(self) -> None:
        """Starts a real run and kills its container once the move starts, as a node loss would."""
        job = self.start_job(DRY_RUN="false")
        assert job.stdout
        for line in job.stdout:
            if json.loads(line)["event"] == "item_planned":
                break
        containers = subprocess.run(
            ["docker", "ps", "--quiet", "--filter"]
            + ["label=com.docker.compose.project=unbalanced-gather", "--filter"]
            + ["label=com.docker.compose.service=gather"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.split()
        subprocess.run(["docker", "kill", *containers], capture_output=True, check=True)
        job.wait()
        assert self.api().status() != gather.IDLE

    def mock(self, *args: str) -> str:
        result = self.compose("exec", "unbalanced", "mock", *args)
        assert result.returncode == 0, result.stderr
        return result.stdout

    def layout(self) -> dict[str, dict[str, int]]:
        return json.loads(self.mock("layout"))

    def api(self) -> Any:
        return gather.Unbalanced("http://localhost:7090", "admin", PASSWORD)


@pytest.fixture
def array(tmp_path: Path) -> Iterator[Callable[[dict[str, Any]], Array]]:
    def start(scenario: dict[str, Any]) -> Array:
        seeded = Array(tmp_path, {"ages_read": "2026-12-08"} | scenario)
        seeded.start()
        return seeded

    yield start
    subprocess.run(
        ["docker", "compose", "down"], cwd=HERE, capture_output=True, check=False
    )


def of(events: Events, name: str) -> Events:
    return [event for event in events if event["event"] == name]


def targets(events: Events) -> dict[str, str]:
    return {event["item"]: event["target"] for event in of(events, "item_planned")}


YOUNG, MID, OLD = 8700, 37000, 70000


def test_dry_run_plans_targets_in_order_without_moving(array):
    seeded = array(
        {
            "disks": {
                "disk1": disk("Y1", 7000, YOUNG),
                "disk2": disk("Y2", 6000, 15000),
                "disk3": disk("M1", 7000, MID),
                "disk4": disk("O1", 7000, OLD),
                "disk5": disk("UNKNOWN", 5000),
                "disk6": disk("M2", 7000, MID),
            },
            "items": [
                # Mostly on a mid-age disk, but the youngest group wins over less copying.
                series(
                    "media/tv/Young Beats Copy",
                    "continuing",
                    disk3={"S1": 100},
                    disk4={"S2": 10},
                ),
                # A disk missing from the age file counts as new; least copying wins there.
                series(
                    "media/anime/Unknown Newest",
                    "continuing",
                    disk5={"S1": 50},
                    disk3={"S2": 60},
                ),
                series(
                    "media/tv/Least Copy", "ended", disk2={"S1": 80}, disk6={"S2": 20}
                ),
                # Equal copying on every young disk: most free space afterwards wins.
                movie(
                    "media/movies/Most Free", disk3={"Movie": 30}, disk4={"Subs": 30}
                ),
                series("media/tv/Single Disk", "ended", disk4={"S1": 10}),
            ],
        }
    )
    before = seeded.layout()
    code, events = seeded.run(DRY_RUN="true")
    assert code == 0, events
    planned = targets(events)
    assert list(planned) == [
        "media/anime/Unknown Newest",
        "media/tv/Young Beats Copy",
        "media/tv/Least Copy",
        "media/movies/Most Free",
    ]
    assert planned == {
        "media/anime/Unknown Newest": "/mnt/disk5",
        "media/tv/Young Beats Copy": "/mnt/disk1",
        "media/tv/Least Copy": "/mnt/disk2",
        "media/movies/Most Free": "/mnt/disk1",
    }
    assert seeded.layout() == before


def test_free_space_minimums(array):
    seeded = array(
        {
            "disks": {
                "disk1": disk("Y1", 3400, YOUNG),
                "disk2": disk("M1", 7000, MID),
                "disk3": disk("M2", 7000, MID),
                "disk4": disk("O1", 7000, OLD),
            },
            "items": [
                # Leaves 3300 on disk1, above the 3072 minimum for airing shows.
                series(
                    "media/tv/Airing First",
                    "continuing",
                    disk3={"S1": 60},
                    disk4={"S2": 40},
                ),
                # Would leave 3000 on disk1: enough for an ended show, but disk1 now holds an
                # airing show, so its 3072 minimum applies.
                series(
                    "media/tv/Ended Later",
                    "ended",
                    disk2={"S1": 200},
                    disk4={"S2": 100},
                ),
            ],
        }
    )
    code, events = seeded.run(DRY_RUN="true")
    assert code == 0, events
    assert targets(events) == {
        "media/tv/Airing First": "/mnt/disk1",
        "media/tv/Ended Later": "/mnt/disk2",
    }


NARROW = {
    "disks": {"disk1": disk("Y1", 2000, YOUNG), "disk2": disk("M1", 2000, MID)},
    "items": [
        series("media/tv/Airing", "continuing", disk1={"S1": 20}, disk2={"S2": 20}),
        series("media/tv/Ended", "ended", disk1={"S1": 20}, disk2={"S2": 30}),
    ],
}


def test_item_without_qualifying_disk_goes_to_manual_list(array):
    seeded = array(NARROW)
    code, events = seeded.run(DRY_RUN="true")
    assert code == 0, events
    assert [(e["item"], e["reason"]) for e in of(events, "item_manual")] == [
        ("media/tv/Airing", "no_target")
    ]
    assert targets(events) == {"media/tv/Ended": "/mnt/disk1"}


def test_preconditions_skip_the_night_or_fail_the_run(array):
    seeded = array(NARROW)

    code, events = seeded.run(EXPECTED_UNBALANCED_VERSION="1999.01.01")
    assert code == 1
    assert "1999.01.01" in of(events, "run_failed")[0]["error"]

    def skipped(**env: str) -> str:
        code, events = seeded.run(**env)
        assert code == 0, events
        assert not of(events, "item_planned")
        return of(events, "night_skipped")[0]["reason"]

    assert skipped(WINDOW_END="00:00:00") == "outside_window"

    seeded.mock("parity", "on")
    assert skipped() == "parity_check"
    seeded.mock("parity", "off")

    api = seeded.api()
    api.call("PUT", "/config/dryRun")
    assert skipped(DRY_RUN="false") == "unbalanced_dry_run"
    api.call("PUT", "/config/dryRun")

    api.call("PUT", "/config/rsyncArgs", ["-X", "--bwlimit=500"])
    plan = api.plan("media/tv/Ended", FAR_FUTURE, 0.5)
    api.command("gather:move", {"planID": plan["id"], "target": "/mnt/disk2"})
    try:
        assert skipped() == "unbalanced_busy"
    finally:
        api.command("stop")
        api.wait_idle(0.5)


MOVE = {
    "disks": {
        "disk1": disk("Y1", 3500, YOUNG),
        "disk2": disk("M1", 5000, MID),
        "disk3": disk("O1", 5000, OLD),
    },
    "items": [
        series("media/tv/Mover", "ended", disk2={"S1": 30}, disk3={"S2": 30}),
    ],
}
SLOW = ["-X", "--bwlimit=1000"]
# Unbalanced's opKind for a gather move.
GATHER_MOVE = 6


def item_files(layout: dict[str, dict[str, int]]) -> list[tuple[str, str, int]]:
    """(disk, path, bytes) of every file of the MOVE item."""
    return sorted(
        (name, path, size)
        for name, files in layout.items()
        for path, size in files.items()
        if path.startswith("media/tv/Mover/")
    )


def intact(before: list[tuple[str, str, int]], after: list[tuple[str, str, int]]):
    """Every original file exists exactly once, at full size, wherever it is now."""
    return sorted((p, s) for _, p, s in before) == sorted((p, s) for _, p, s in after)


def test_move_gathers_item_onto_one_disk(array):
    seeded = array(MOVE)
    before = item_files(seeded.layout())
    code, events = seeded.run(DRY_RUN="false")
    assert code == 0, events
    planned = of(events, "item_planned")[0]
    # Mock files are root-owned 644, which Unbalanced warns about; the gather still runs.
    assert sum(planned["permission_warnings"].values()) > 0
    assert of(events, "item_done")[0]["target"] == "/mnt/disk1"
    after = item_files(seeded.layout())
    assert intact(before, after)
    assert {name for name, _, _ in after} == {"disk1"}
    assert of(events, "rsync_args_updated")[0]["current"] == ["-X", "--no-partial"]


def test_window_end_stops_and_next_run_resumes_on_saved_disk(array):
    seeded = array(MOVE)
    seeded.api().call("PUT", "/config/rsyncArgs", SLOW)
    before = item_files(seeded.layout())

    code, events = seeded.run(DRY_RUN="false", WINDOW_END=window_end(30))
    assert code == 0, events
    assert of(events, "item_stopped")[0]["target"] == "/mnt/disk1"
    # A stopped copy leaves no truncated file behind.
    assert intact(before, item_files(seeded.layout()))

    code, events = seeded.run(DRY_RUN="false")
    assert code == 0, events
    assert of(events, "item_resumed")[0]["target"] == "/mnt/disk1"
    assert of(events, "item_done")[0]["target"] == "/mnt/disk1"
    after = item_files(seeded.layout())
    assert intact(before, after)
    assert {name for name, _, _ in after} == {"disk1"}


def test_next_run_adopts_move_of_killed_run_and_finishes_item(array):
    seeded = array(MOVE)
    seeded.api().call("PUT", "/config/rsyncArgs", SLOW)
    before = item_files(seeded.layout())
    seeded.kill_job_during_move()

    code, events = seeded.run(DRY_RUN="false")
    assert code == 0, events
    assert of(events, "operation_adopted")[0]["kind"] == GATHER_MOVE
    assert of(events, "item_done")[0]["target"] == "/mnt/disk1"
    assert not of(events, "item_planned") + of(events, "item_resumed")
    after = item_files(seeded.layout())
    assert intact(before, after)
    assert {name for name, _, _ in after} == {"disk1"}


def test_next_run_stops_adopted_move_at_window_end(array):
    seeded = array(MOVE)
    seeded.api().call("PUT", "/config/rsyncArgs", SLOW)
    before = item_files(seeded.layout())
    seeded.kill_job_during_move()

    code, events = seeded.run(DRY_RUN="false", WINDOW_END=window_end(15))
    assert code == 0, events
    assert of(events, "operation_adopted"), events
    assert of(events, "night_skipped")[0]["reason"] == "outside_window"
    assert seeded.api().status() == gather.IDLE
    assert intact(before, item_files(seeded.layout()))

    code, events = seeded.run(DRY_RUN="false")
    assert code == 0, events
    assert of(events, "item_resumed")[0]["target"] == "/mnt/disk1"
    assert of(events, "item_done")[0]["target"] == "/mnt/disk1"


def test_saved_target_that_no_longer_fits_goes_to_manual_list(array):
    seeded = array(MOVE)
    seeded.api().call("PUT", "/config/rsyncArgs", SLOW)
    before = item_files(seeded.layout())
    code, events = seeded.run(DRY_RUN="false", WINDOW_END=window_end(30))
    assert of(events, "item_stopped"), events

    seeded.mock("leave", "disk1", "1000")
    code, events = seeded.run(DRY_RUN="false")
    assert code == 0, events
    assert [(e["item"], e["reason"]) for e in of(events, "item_manual")] == [
        ("media/tv/Mover", "target_full")
    ]
    assert not of(events, "item_planned")
    assert intact(before, item_files(seeded.layout()))


def test_failed_copy_goes_to_manual_list_and_keeps_source(array):
    seeded = array(MOVE)
    seeded.api().call("PUT", "/config/rsyncArgs", SLOW)
    before = item_files(seeded.layout())
    job = seeded.start_job(DRY_RUN="false")
    assert job.stdout
    events: Events = []
    for line in job.stdout:
        events.append(json.loads(line))
        if events[-1]["event"] == "item_planned":
            # The target fills up while the copy runs.
            seeded.mock("leave", "disk1", "5")
    assert job.wait() == 0, events
    manual = of(events, "item_manual")
    assert [(e["item"], e["reason"]) for e in manual] == [
        ("media/tv/Mover", "copy_failed")
    ]
    assert intact(before, item_files(seeded.layout()))


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, *sys.argv[1:]]))
