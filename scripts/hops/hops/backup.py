"""Backup domain: Volsync + CNPG backup status and Kopia snapshot inspection."""

from __future__ import annotations

import click

from hops._click import HelpfulGroup
from hops.backup_inspect import inspect_backup, list_backups
from hops.backup_now import snapshot_now
from hops.core.format import age_str, info, section, table, truncate
from hops.core.runner import kubectl_json


@click.group(cls=HelpfulGroup)
def cli():
    """Backup operations: status overview and Kopia snapshot inspection."""


@cli.command()
def status():
    """Backup health: Volsync sync times and CNPG scheduled backups."""
    # Volsync ReplicationSources
    vs_data = kubectl_json("replicationsources")
    vs_rows = []
    for item in vs_data.get("items", []):
        meta = item.get("metadata", {})
        ns = meta.get("namespace", "")
        name = meta.get("name", "")
        st = item.get("status", {})
        last_sync = st.get("lastSyncTime")
        sync_age = age_str(last_sync) + " ago" if last_sync else "never"
        vs_rows.append([ns, name, sync_age])
    vs_rows.sort(key=lambda r: (r[0], r[1]))
    section("Volsync")
    if vs_rows:
        table(["NAMESPACE", "NAME", "LAST SYNC"], vs_rows)
    else:
        info("No ReplicationSources found.")

    # CNPG ScheduledBackups + most recent Backup result per cluster
    sb_data = kubectl_json("scheduledbackups")
    if not sb_data.get("items"):
        section("CNPG Backups")
        info("No ScheduledBackups found.")
        return

    # Index most recent backup per cluster
    bk_data = kubectl_json("backups.postgresql.cnpg.io")
    latest: dict[str, dict] = {}
    for item in bk_data.get("items", []):
        meta = item.get("metadata", {})
        ns = meta.get("namespace", "")
        cluster = item.get("spec", {}).get("cluster", {}).get("name", "")
        key = f"{ns}/{cluster}"
        st = item.get("status", {})
        started = st.get("startedAt") or meta.get("creationTimestamp", "")
        if key not in latest or started > latest[key].get("started", ""):
            latest[key] = {
                "error": st.get("error", ""),
                "name": meta.get("name", ""),
                "started": started,
                "phase": st.get("phase", "unknown"),
            }

    cnpg_rows = []
    failure_rows = []
    for item in sb_data.get("items", []):
        meta = item.get("metadata", {})
        ns = meta.get("namespace", "")
        cluster = item.get("spec", {}).get("cluster", {}).get("name", "")
        schedule = item.get("spec", {}).get("schedule", "?")
        key = f"{ns}/{cluster}"
        bk = latest.get(key, {})
        phase = bk.get("phase", "none")
        bk_age = age_str(bk["started"]) + " ago" if bk.get("started") else "never"
        cnpg_rows.append([ns, cluster, schedule, phase, bk_age])
        if phase == "failed":
            failure_rows.append(
                [ns, cluster, bk.get("name", "?"), truncate(bk.get("error", "unknown"))]
            )
    cnpg_rows.sort(key=lambda r: (r[0], r[1]))
    section("CNPG Backups")
    table(["NAMESPACE", "CLUSTER", "SCHEDULE", "LAST STATUS", "LAST BACKUP"], cnpg_rows)
    if failure_rows:
        section("CNPG Backup Failures")
        table(["NAMESPACE", "CLUSTER", "BACKUP", "ERROR"], failure_rows)


@cli.command("list")
@click.option(
    "-n",
    "--namespace",
    "namespaces",
    multiple=True,
    help="Include a namespace; repeat to include more than one.",
)
@click.option(
    "--sort",
    "sort_by",
    type=click.Choice(["size", "last-snapshot"]),
    default="size",
    show_default=True,
)
def list_command(namespaces: tuple[str, ...], sort_by: str):
    """List the latest Kopia backup for each source."""
    list_backups(namespaces, sort_by)


@cli.command("now")
@click.argument("app")
@click.option(
    "-n",
    "--namespace",
    help="Namespace of the SnapshotPolicy (searches all if omitted).",
)
@click.option("--tag", "tags", multiple=True, help="Kopia tag KEY=VALUE; repeatable.")
@click.option(
    "--pin",
    is_flag=True,
    help="Exempt from retention, which otherwise keeps only the newest snapshot per day.",
)
@click.option(
    "--timeout",
    type=click.IntRange(min=1),
    default=1800,
    show_default=True,
    help="Seconds to wait; the run continues in the cluster after a timeout.",
)
def now_command(
    app: str, namespace: str | None, tags: tuple[str, ...], pin: bool, timeout: int
):
    """Back up an app's PVC now with its Kopiur SnapshotPolicy and wait for the result.

    Creates one manual Snapshot, the object a SnapshotSchedule creates nightly. Refuses while
    another run of the same policy is unfinished, and reports size beside the previous backup.
    Pin a backup that must survive later runs, such as one taken before an irreversible upgrade.
    """
    snapshot_now(app, namespace, tags, pin, timeout)


@cli.command("inspect")
@click.argument("app")
@click.option("-n", "--namespace", help="Namespace containing the ReplicationSource.")
@click.option(
    "--path", default="", help="Directory below the snapshot root to inspect."
)
@click.option("--limit", type=click.IntRange(min=1), default=30, show_default=True)
@click.option("--json", "as_json", is_flag=True, help="Emit machine-readable JSON.")
def inspect_command(
    app: str,
    namespace: str | None,
    path: str,
    limit: int,
    as_json: bool,
):
    """Rank contents and mounts for an app's latest Kopia backup."""
    inspect_backup(app, namespace, path, limit, as_json)
