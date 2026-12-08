#!/usr/bin/env python3
# /// script
# requires-python = ">=3.13"
# dependencies = ["PyYAML==6.0.4"]
# ///
"""Fake Unraid array for the real Unbalanced program.

Unbalanced finds the array through /var/local/emhttp/var.ini and disks.ini, measures each disk with
df on /mnt/<disk>, and moves data with rsync. This script builds those from a scenario file: one
size-limited tmpfs per data disk, the fake Unraid status files, and the Sonarr and Radarr list
responses the gather job reads (served by the compose `arr` service from /fixtures/arr).

Sizes scale down 1024 times: a scenario's GiB become MiB on the fake disks, so a real TiB is a mock
GiB, the same as Unbalanced's fixed per-disk reserve.

Commands (run inside the container with `mock <command>`):
  start              seed the scenario, run Unbalanced, and set its login password
  ready              exit 0 once Unbalanced accepts logins (compose healthcheck)
  layout             print {disk: {path: bytes}} for every file under media/ as JSON
  parity on|off      start or end a fake parity check
  fill DISK GIB      add a filler file of the scenario size GIB to a disk
  leave DISK GIB     add a filler file that leaves only GIB (scenario size) free on a disk
"""

import json
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import yaml

MIB = 1024 * 1024
EMHTTP = Path("/var/local/emhttp")
PLUGIN = Path("/boot/config/plugins/unbalanced")
PROGRAM = "/usr/local/emhttp/plugins/unbalanced/unbalanced"
FIXTURES = Path("/fixtures")
READY = Path("/tmp/ready")
PORT = "7090"
API = f"http://127.0.0.1:{PORT}/api"


def scenario() -> dict[str, Any]:
    name = os.environ["SCENARIO"]
    return yaml.safe_load(Path(f"/scenarios/{name}.yaml").read_text())


def write_ini(
    path: Path, sections: dict[str, dict[str, Any]] | None, top: dict[str, Any]
) -> None:
    lines = [f'{key}="{value}"' for key, value in top.items()]
    for name, values in (sections or {}).items():
        lines.append(f'["{name}"]')
        lines.extend(f'{key}="{value}"' for key, value in values.items())
    path.write_text("\n".join(lines) + "\n")


def write_var_ini(disks: int, resync: bool) -> None:
    write_ini(
        EMHTTP / "var.ini",
        None,
        {
            "NAME": "mock",
            "mdState": "STARTED",
            "mdNumDisks": disks + 1,
            "mdNumProtected": disks + 1,
            "sbSynced": int(time.time()),
            "sbSyncErrs": 0,
            "mdResync": 1 if resync else 0,
            "mdResyncPos": 1 if resync else 0,
        },
    )


def write_disks_ini(disks: dict[str, dict[str, Any]]) -> None:
    sections = {
        "parity": {"idx": 0, "name": "parity", "id": "MOCK_PARITY", "type": "Parity"}
    }
    for idx, (name, disk) in enumerate(disks.items(), start=1):
        sections[name] = {
            "idx": idx,
            "name": name,
            "device": f"sd{chr(ord('a') + idx)}",
            "id": disk["serial"],
            "type": "Data",
            "status": "DISK_OK",
            "fsType": "xfs",
        }
    write_ini(EMHTTP / "disks.ini", sections, {})


def allocate(path: Path, gib: float) -> int:
    size = int(gib * MIB)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as file:
        os.posix_fallocate(file.fileno(), 0, size)
    return size


def seed_disks(data: dict[str, Any]) -> None:
    used: dict[str, float] = {name: 0 for name in data["disks"]}
    for item in data["items"]:
        for disk, seasons in item["parts"].items():
            used[disk] += sum(seasons.values())

    for name, disk in data["disks"].items():
        mount = Path("/mnt") / name
        mount.mkdir(parents=True, exist_ok=True)
        size = int((disk["free"] + used[name]) * MIB)
        subprocess.run(
            ["mount", "-t", "tmpfs", "-o", f"size={size}", "tmpfs", str(mount)],
            check=True,
        )

    for item in data["items"]:
        for disk, seasons in item["parts"].items():
            for season, gib in seasons.items():
                allocate(
                    Path("/mnt") / disk / item["folder"] / season / f"{season}.mkv", gib
                )


def arr_record(index: int, item: dict[str, Any]) -> dict[str, Any]:
    size = int(sum(sum(seasons.values()) for seasons in item["parts"].values()) * MIB)
    path = "/" + item["folder"]
    title = Path(item["folder"]).name
    if item["instance"].startswith("sonarr"):
        status = item["status"]
        return {
            "id": index,
            "title": title,
            "path": path,
            "status": status,
            "statistics": {"sizeOnDisk": size},
        }
    return {
        "id": index,
        "title": title,
        "path": path,
        "hasFile": True,
        "sizeOnDisk": size,
    }


def seed_arr(data: dict[str, Any]) -> None:
    lists: dict[str, list[dict[str, Any]]] = {
        name: []
        for name in ("sonarr", "sonarr-anime", "radarr", "radarr-4k", "radarr-anime")
    }
    for index, item in enumerate(data["items"], start=1):
        lists[item["instance"]].append(arr_record(index, item))
    for instance, records in lists.items():
        endpoint = "series" if instance.startswith("sonarr") else "movie"
        target = FIXTURES / "arr" / instance / "api" / "v3" / endpoint
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(records))


def seed_ages(data: dict[str, Any]) -> None:
    ages = {
        disk["serial"]: {"power_on_hours": disk["hours"], "read": data["ages_read"]}
        for disk in data["disks"].values()
        if "hours" in disk
    }
    (FIXTURES / "disk-ages.yaml").write_text(yaml.safe_dump(ages))


def request(
    method: str, path: str, body: dict[str, Any] | None = None
) -> dict[str, Any]:
    payload = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"{API}{path}", data=payload, method=method)
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=5) as response:
        return json.load(response)


def wait_for_server() -> None:
    for _ in range(100):
        try:
            request("GET", "/auth/status")
            return
        except (urllib.error.URLError, ConnectionError):
            time.sleep(0.2)
    sys.exit("unbalanced did not start")


def start() -> None:
    data = scenario()
    EMHTTP.mkdir(parents=True, exist_ok=True)
    PLUGIN.mkdir(parents=True, exist_ok=True)
    (PLUGIN / "unbalanced.env").touch()
    seed_disks(data)
    write_var_ini(len(data["disks"]), data.get("parity_check", False))
    write_disks_ini(data["disks"])
    FIXTURES.mkdir(parents=True, exist_ok=True)
    seed_arr(data)
    seed_ages(data)

    server = subprocess.Popen([PROGRAM, "--port", PORT])
    signal.signal(signal.SIGTERM, lambda *_: server.terminate())
    wait_for_server()
    if not request("GET", "/auth/status")["configured"]:
        request("POST", "/auth/setup", {"password": os.environ["MOCK_PASSWORD"]})
    READY.touch()
    sys.exit(server.wait())


def ready() -> None:
    sys.exit(0 if READY.exists() else 1)


def layout() -> None:
    files: dict[str, dict[str, int]] = {}
    for mount in sorted(Path("/mnt").glob("disk*")):
        files[mount.name] = {
            str(path.relative_to(mount)): path.stat().st_size
            for path in (mount / "media").rglob("*")
            if path.is_file()
        }
    print(json.dumps(files))


def parity(state: str) -> None:
    write_var_ini(len(scenario()["disks"]), state == "on")


def fill(disk: str, gib: str) -> None:
    allocate(Path("/mnt") / disk / "filler" / f"{time.time_ns()}.bin", float(gib))


def leave(disk: str, gib: str) -> None:
    stats = os.statvfs(Path("/mnt") / disk)
    free = stats.f_bavail * stats.f_frsize / MIB
    fill(disk, str(free - float(gib)))


def main() -> None:
    commands = {
        "start": start,
        "ready": ready,
        "layout": layout,
        "parity": parity,
        "fill": fill,
        "leave": leave,
    }
    command, *args = sys.argv[1:]
    commands[command](*args)


if __name__ == "__main__":
    main()
