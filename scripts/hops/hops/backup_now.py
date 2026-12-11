"""Run an app's Kopiur SnapshotPolicy now and report the result beside the previous backup.

Controlled exception to the hops read-only rule: it creates one manual Snapshot, the same object a
SnapshotSchedule creates on its cron slot, so a backup can precede a risky change without waiting
for the nightly run.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any, Never

import click

from hops.core.format import age, age_str, human_bytes, info, kv, section, truncate
from hops.core.runner import kubectl_json, run

_POLICIES = "snapshotpolicies.kopiur.home-operations.com"
_SNAPSHOTS = "snapshots.kopiur.home-operations.com"
_POLICY_LABEL = "kopiur.home-operations.com/config"
_FINISHED = {"Succeeded", "Unchanged", "Failed"}


def snapshot_now(
    app: str, namespace: str | None, tags: tuple[str, ...], pin: bool, timeout: int
) -> None:
    """Snapshot an app's PVC now, refusing while another run of the same policy is in flight.

    Unpinned, the snapshot joins GFS retention, which keeps one snapshot per day: it replaces
    earlier snapshots from the same day, and a later same-day run replaces it in turn.
    """
    policy = _resolve_policy(app, namespace)
    name = policy["metadata"]["name"]
    ns = policy["metadata"]["namespace"]

    snapshots = kubectl_json(_SNAPSHOTS, "-l", f"{_POLICY_LABEL}={name}", namespace=ns)
    items = snapshots.get("items", [])
    running = [item for item in items if _phase(item) not in _FINISHED]
    if running:
        current = running[0]
        _fail(
            f"snapshot {current['metadata']['name']} is still {_phase(current)} "
            f"({_waiting_on(current)}); wait for it instead of starting another"
        )
    previous = _latest_success(items)

    stamp = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
    snapshot_name = f"{name}-manual-{stamp}"
    args = ["kubectl", "kopiur", "snapshot", "now", "--policy", name, "-n", ns]
    args += ["--name", snapshot_name, "--wait", "--timeout", f"{timeout}s"]
    for tag in tags:
        args += ["--tag", tag]
    if pin:
        args.append("--pin")
    result = run(args, timeout=timeout + 60)

    fetched = run(["kubectl", "get", _SNAPSHOTS, snapshot_name, "-n", ns, "-o", "json"])
    if fetched.returncode != 0:
        output = (result.stderr or result.stdout or "no output").strip().splitlines()
        _fail(f"kubectl kopiur did not create {snapshot_name}: {output[-1]}")
    created = json.loads(fetched.stdout)
    _report(created, previous)
    if _phase(created) not in {"Succeeded", "Unchanged"}:
        raise SystemExit(1)


def _resolve_policy(app: str, namespace: str | None) -> dict[str, Any]:
    items = kubectl_json(_POLICIES, namespace=namespace).get("items", [])
    exact = [item for item in items if item["metadata"]["name"] == app]
    if len(exact) == 1:
        return exact[0]
    if exact:
        namespaces = ", ".join(sorted(item["metadata"]["namespace"] for item in exact))
        _fail(
            f"SnapshotPolicy {app!r} exists in several namespaces; use -n ({namespaces})"
        )
    similar = sorted(
        f"{item['metadata']['namespace']}/{item['metadata']['name']}"
        for item in items
        if app.lower() in item["metadata"]["name"].lower()
    )
    hint = (
        f"; similar: {', '.join(similar)}"
        if similar
        else "; is the app using the kopiur component?"
    )
    _fail(f"no SnapshotPolicy named {app!r}{hint}")


def _latest_success(items: list[dict[str, Any]]) -> dict[str, Any] | None:
    done = [item for item in items if _phase(item) == "Succeeded"]
    return max(
        done, key=lambda item: item["metadata"]["creationTimestamp"], default=None
    )


def _phase(snapshot: dict[str, Any]) -> str:
    return snapshot.get("status", {}).get("phase", "Pending")


def _waiting_on(snapshot: dict[str, Any]) -> str:
    """Name the first unmet condition, which says what an unfinished run is waiting for."""
    for condition in snapshot.get("status", {}).get("conditions", []):
        if (
            condition.get("status") == "False"
            and condition.get("type") != "Reconciling"
        ):
            return truncate(condition.get("message", condition.get("reason", "")), 100)
    return f"started {age_str(snapshot['metadata']['creationTimestamp'])} ago"


def _report(snapshot: dict[str, Any], previous: dict[str, Any] | None) -> None:
    status = snapshot.get("status", {})
    meta = snapshot["metadata"]
    phase = _phase(snapshot)
    pairs = [("snapshot", f"{meta['namespace']}/{meta['name']}"), ("phase", phase)]
    if snapshot.get("spec", {}).get("pin"):
        pairs.append(
            ("pinned", "yes; unpin with spec.pin=false or delete it when done")
        )

    end = status.get("timing", {}).get("endTime")
    if end:
        started = datetime.fromisoformat(meta["creationTimestamp"])
        pairs.append(
            ("took", age((datetime.fromisoformat(end) - started).total_seconds()))
        )
    if phase == "Succeeded":
        pairs.append(
            ("kopia id", status.get("snapshot", {}).get("kopiaSnapshotID", "?"))
        )
        pairs.append(("size", human_bytes(status.get("stats", {}).get("sizeBytes", 0))))
        pairs.append(("new files", str(status.get("stats", {}).get("filesNew", 0))))
    elif phase == "Failed":
        failure = status.get("failure", {})
        pairs.append(
            (
                "failed in",
                f"{failure.get('op', '?')} ({failure.get('kopiaErrorClass', '?')})",
            )
        )
        tail = (
            (failure.get("stderrTail") or status.get("logTail") or "")
            .strip()
            .splitlines()
        )
        pairs.append(
            ("error", truncate(tail[-1] if tail else "see the mover Job logs"))
        )
    elif phase != "Unchanged":
        pairs.append(("waiting on", _waiting_on(snapshot)))
        pairs.append(("note", "the wait timed out; the run continues in the cluster"))

    if previous:
        prev_size = previous.get("status", {}).get("stats", {}).get("sizeBytes", 0)
        prev_age = age_str(previous["metadata"]["creationTimestamp"])
        pairs.append(
            (
                "previous",
                f"{previous['metadata']['name']}, {prev_age} ago, {human_bytes(prev_size)}",
            )
        )
    else:
        pairs.append(("previous", "none"))

    section("BACKUP")
    kv(pairs)
    if phase == "Unchanged":
        info(
            "Nothing changed since the previous snapshot, so kopia created no new one."
        )


def _fail(message: str) -> Never:
    click.echo(f"error: {message}", err=True)
    raise SystemExit(1)
