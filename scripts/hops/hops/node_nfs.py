"""Capture a node's NFS client state: transports, mount counters, and stuck tasks.

Built for a stalled NFS client (docs/investigations/2026-12-05-lucy-nfs-client-stall.md): a reboot
destroys this state, so the command prints a summary and saves every raw read to a local directory.
Stuck tasks are found from each process's main thread only; a multithreaded app whose main thread
waits elsewhere (for example in a futex) is not listed even when its worker threads are stuck.
"""

from __future__ import annotations

import tempfile
import time
from pathlib import Path

import click

from hops.core.format import kv, section, table, truncate
from hops.core.runner import run

_SWITCHES = "/sys/kernel/sunrpc/xprt-switches"
_STACK_SAMPLES = 3
_TASK_LIMIT = 20


class _Capture:
    """Reads files from one node with talosctl and keeps each raw result for saving."""

    def __init__(self, ip: str) -> None:
        self.ip = ip
        self.files: dict[str, str] = {}

    def talosctl(self, name: str, *args: str) -> str | None:
        result = run(["talosctl", "-n", self.ip, *args], timeout=20)
        output = result.stdout if result.returncode == 0 else None
        self.files[name] = (
            output if output is not None else f"error: {result.stderr.strip()}\n"
        )
        return output

    def read(self, path: str) -> str | None:
        return self.talosctl(path.strip("/").replace("/", "_"), "read", path)

    def entries(self, path: str) -> list[str]:
        output = self.talosctl(
            path.strip("/").replace("/", "_") + ".list", "list", path
        )
        return [
            line.strip() for line in (output or "").splitlines()[1:] if line.strip()
        ]

    def save(self, node: str) -> Path:
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        directory = Path(tempfile.gettempdir()) / f"hops-nfs-{node}-{stamp}"
        directory.mkdir(parents=True)
        for name, content in self.files.items():
            (directory / name).write_text(content)
        return directory


def _transports(capture: _Capture) -> None:
    section("TRANSPORTS")
    rows = []
    for switch in (e for e in capture.entries(_SWITCHES) if e.startswith("switch-")):
        info = capture.read(f"{_SWITCHES}/{switch}/xprt_switch_info") or ""
        queue = next(
            (
                line.split("=")[1]
                for line in info.splitlines()
                if line.startswith("queue_len=")
            ),
            "?",
        )
        for xprt in (
            e for e in capture.entries(f"{_SWITCHES}/{switch}") if e.startswith("xprt-")
        ):
            base = f"{_SWITCHES}/{switch}/{xprt}"
            state = (
                (capture.read(f"{base}/xprt_state") or "?")
                .replace("state=", "")
                .split()
            )
            dst = (capture.read(f"{base}/dstaddr") or "?").strip()
            src = (capture.read(f"{base}/srcaddr") or "?").strip()
            detail = capture.read(f"{base}/xprt_info") or ""
            port = next(
                (f.split("=")[1] for f in detail.split() if f.startswith("src_port=")),
                "<closed>",
            )
            rows.append([switch, xprt, dst, src, port, " ".join(state) or "?", queue])
    if not rows:
        click.echo("(none: the node has no NFS client)")
        return
    table(["SWITCH", "XPRT", "DST", "SRC", "SRC_PORT", "STATE", "QUEUE"], rows)


def _mounts(capture: _Capture) -> None:
    section("MOUNTS")
    stats = capture.read("/proc/1/mountstats") or ""
    mounts = [
        line.split()[1] for line in stats.splitlines() if " with fstype nfs" in line
    ]
    xprt_lines = sorted(
        {
            line.split(":", 1)[1].strip()
            for line in stats.splitlines()
            if "xprt:" in line
        }
    )
    pairs = [
        ("NFS mounts", str(len(mounts))),
        ("Exports", ", ".join(sorted(set(mounts))) or "-"),
    ]
    for line in xprt_lines:
        fields = line.split()
        if fields[0] != "tcp" or len(fields) < 9:
            pairs.append(("xprt", line))
            continue
        # The source port and the sends/recvs gap are not socket or pending-request indicators:
        # healthy transports also show port 0 and a lasting gap. Socket state is under TRANSPORTS.
        pairs.append(
            (
                "xprt",
                f"connects={fields[3]} idle={fields[5]}s sends={fields[6]} recvs={fields[7]}",
            )
        )
    rpc = next(
        (
            line.split()
            for line in (capture.read("/proc/net/rpc/nfs") or "").splitlines()
            if line.startswith("rpc ")
        ),
        None,
    )
    if rpc and len(rpc) >= 4:
        pairs.append(
            ("RPC calls", f"{rpc[1]} (retrans {rpc[2]}, authrefresh {rpc[3]})")
        )
    kv(pairs)


def _stuck_tasks(capture: _Capture) -> None:
    section("STUCK TASKS (state D)")
    rows = []
    stacks: dict[str, str] = {}
    for line in (capture.talosctl("processes", "processes") or "").splitlines()[1:]:
        fields = line.split(None, 8)
        if len(fields) < 9 or fields[2] != "D":
            continue
        pid = fields[1]
        if len(rows) == _TASK_LIMIT:
            rows.append(["...", "", "(more not inspected)"])
            break
        wchan = (capture.read(f"/proc/{pid}/wchan") or "?").strip()
        stack = capture.read(f"/proc/{pid}/stack") or ""
        if wchan not in stacks and len(stacks) < _STACK_SAMPLES:
            stacks[wchan] = stack
        rows.append([pid, wchan, truncate(fields[8], 80)])
    if not rows:
        click.echo("(none)")
        return
    table(["PID", "WCHAN", "COMMAND"], rows)
    for wchan, stack in stacks.items():
        click.echo(f"\nstack ({wchan}):")
        click.echo(stack.rstrip() or "(unavailable)")


def show_nfs(node: str, ip: str) -> None:
    capture = _Capture(ip)
    _transports(capture)
    _mounts(capture)
    _stuck_tasks(capture)
    directory = capture.save(node)
    click.echo(f"\nraw capture: {directory}")
