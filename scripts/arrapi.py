#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["click", "httpx"]
# ///
"""CLI for querying and mutating Sonarr/Radarr instances via their APIs.

Instances are resolved by name. API keys and domain are read from environment
variables; nothing is hardcoded or stored on disk.

Examples:
    arrapi.py instances
    arrapi.py get sonarr /api/v3/system/status
    arrapi.py get --all /api/v3/indexer
    arrapi.py put radarr /api/v3/indexer/17 -d '{"id": 17, ...}'
    arrapi.py queue sonarr-anime
    arrapi.py --timeout 120 queue --all
    arrapi.py indexer list --all
    arrapi.py indexer fix-seeds --all --dry-run
"""

import json
import os
import sys
from collections.abc import Callable
from dataclasses import dataclass

import click
import httpx

# ---------------------------------------------------------------------------
# Instance registry
# ---------------------------------------------------------------------------

INSTANCES: dict[str, dict] = {
    "sonarr": {
        "key_env": "SONARR_API_KEY",
        "host": "sonarr",
        "type": "sonarr",
    },
    "sonarr-anime": {
        "key_env": "SONARR_ANIME_API_KEY",
        "host": "sonarr-anime",
        "type": "sonarr",
    },
    "radarr": {
        "key_env": "RADARR_API_KEY",
        "host": "radarr",
        "type": "radarr",
    },
    "radarr-4k": {
        "key_env": "RADARR_4K_API_KEY",
        "host": "radarr-4k",
        "type": "radarr",
    },
    "radarr-anime": {
        "key_env": "RADARR_ANIME_API_KEY",
        "host": "radarr-anime",
        "type": "radarr",
    },
}

INSTANCE_NAMES = list(INSTANCES.keys())


def _domain() -> str:
    d = os.environ.get("SECRET_DOMAIN", "")
    if not d:
        click.echo("Error: SECRET_DOMAIN env var is required", err=True)
        raise SystemExit(1)
    return d


def _resolve(name: str) -> dict:
    """Resolve an instance name to its config with API key."""
    if name not in INSTANCES:
        click.echo(
            f"Unknown instance '{name}'. Available: {', '.join(INSTANCE_NAMES)}",
            err=True,
        )
        raise SystemExit(1)
    inst = INSTANCES[name]
    api_key = os.environ.get(inst["key_env"], "")
    if not api_key:
        click.echo(f"Error: {inst['key_env']} env var is required", err=True)
        raise SystemExit(1)
    return {**inst, "api_key": api_key, "name": name}


def _targets(
    instance: str | None, all_instances: bool, type_filter: str | None = None
) -> list[dict]:
    """Build list of target instances from CLI options."""
    if all_instances:
        targets = [_resolve(n) for n in INSTANCE_NAMES]
        if type_filter:
            targets = [t for t in targets if t["type"] == type_filter]
        return targets
    if not instance:
        click.echo("Error: provide an instance name or --all", err=True)
        raise SystemExit(1)
    return [_resolve(instance)]


# ---------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------


def _client(inst: dict) -> httpx.Client:
    return httpx.Client(
        base_url=f"https://{inst['host']}.{_domain()}",
        headers={"X-Api-Key": inst["api_key"]},
        timeout=click.get_current_context().find_root().params["timeout"],
    )


def _request(
    inst: dict,
    method: str,
    path: str,
    body: dict | None = None,
    params: dict | None = None,
):
    """Send a request; every failure surfaces as a one-line ClickException."""
    label = f"{inst['name']}: {method} {path}"
    kwargs = {}
    if body is not None:
        kwargs["json"] = body
    if params is not None:
        kwargs["params"] = params
    try:
        with _client(inst) as c:
            r = c.request(method, path, **kwargs)
        r.raise_for_status()
        return r.json() if r.content else None
    except httpx.TimeoutException as e:
        raise click.ClickException(
            f"{label} timed out; raise the limit with --timeout"
        ) from e
    except httpx.HTTPStatusError as e:
        detail = " ".join(e.response.text.split())[:300] or "empty response"
        raise click.ClickException(
            f"{label} returned HTTP {e.response.status_code}: {detail}"
        ) from e
    except httpx.RequestError as e:
        raise click.ClickException(f"{label} failed: {e}") from e
    except json.JSONDecodeError as e:
        raise click.ClickException(f"{label} returned a non-JSON response") from e


def _get(inst: dict, path: str, params: dict):
    """GET a resource that must have a body."""
    result = _request(inst, "GET", path, params=params)
    if result is None:
        raise click.ClickException(f"{inst['name']}: GET {path} returned no data")
    return result


def _out(data):
    click.echo(json.dumps(data, indent=2))


def _banner(inst: dict):
    click.echo(f"\n{'=' * 60}")
    click.echo(f"  {inst['name']} ({inst['type']})")
    click.echo(f"{'=' * 60}")


def _read_body(data: str | None) -> dict | None:
    """Parse JSON body from --data flag or stdin."""
    if data:
        return json.loads(data)
    if not sys.stdin.isatty():
        raw = sys.stdin.read().strip()
        if raw:
            return json.loads(raw)
    return None


# ---------------------------------------------------------------------------
# Shared CLI options
# ---------------------------------------------------------------------------

INSTANCE_ARG = click.argument(
    "instance", type=click.Choice(INSTANCE_NAMES), required=False
)
ALL_OPT = click.option(
    "--all", "all_instances", is_flag=True, help="Run against all instances"
)
TYPE_OPT = click.option(
    "--type",
    "type_filter",
    type=click.Choice(["sonarr", "radarr"]),
    default=None,
    help="Filter --all to one instance type",
)
DATA_OPT = click.option(
    "--data", "-d", default=None, help="JSON body (or pipe via stdin)"
)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


@click.group()
@click.option(
    "--timeout",
    type=click.FloatRange(min=0, min_open=True),
    default=30,
    show_default=True,
    help="Seconds to wait for each API response",
)
def cli(timeout):
    """Sonarr/Radarr API client."""


@cli.command("instances")
def list_instances():
    """List configured instances and API key status."""
    domain = _domain()
    for name, cfg in INSTANCES.items():
        key_set = "set" if os.environ.get(cfg["key_env"]) else "MISSING"
        click.echo(f"  {name:<16} {cfg['type']:<8} {cfg['host']}.{domain}  [{key_set}]")


# -- HTTP verb commands -----------------------------------------------------


def _http_command(method: str):
    """Factory for GET/POST/PUT/DELETE commands."""

    @cli.command(method.lower())
    @INSTANCE_ARG
    @ALL_OPT
    @TYPE_OPT
    @click.argument("path")
    @DATA_OPT
    def cmd(instance, all_instances, type_filter, path, data):
        body = _read_body(data) if method in ("PUT", "POST") else None
        targets = _targets(instance, all_instances, type_filter)
        multi = len(targets) > 1
        for inst in targets:
            if multi:
                _banner(inst)
            result = _request(inst, method, path, body)
            if result is not None:
                _out(result)

    cmd.__doc__ = (
        f"{method} request: arrapi.py {method.lower()} <instance|--all> <path>"
    )
    return cmd


_http_command("GET")
_http_command("POST")
_http_command("PUT")
_http_command("DELETE")


# -- Queue command ----------------------------------------------------------


@dataclass(frozen=True)
class QueueAdapter:
    """How one application type names its media in queue and import responses.

    `matched` accepts both a queue record and a manual import candidate.
    """

    queue_params: dict
    files_path: str
    files_param: str
    file_id: Callable[[dict], int]
    matched: Callable[[dict], str]


def _sonarr_matched(item: dict) -> str:
    title = (item.get("series") or {}).get("title", "unknown series")
    episodes = item.get("episodes") or [item.get("episode") or {}]
    codes = [
        f"S{e['seasonNumber']:02}E{e['episodeNumber']:02}"
        for e in episodes
        if "episodeNumber" in e
    ]
    return f"{title} {','.join(codes) or 'unknown episode'}"


def _radarr_matched(item: dict) -> str:
    movie = item.get("movie") or {}
    return f"{movie.get('title', 'unknown movie')} ({movie.get('year', '?')})"


QUEUE_ADAPTERS = {
    "sonarr": QueueAdapter(
        queue_params={
            "includeSeries": True,
            "includeEpisode": True,
            "includeUnknownSeriesItems": True,
        },
        files_path="/api/v3/episodefile",
        files_param="episodeFileIds",
        file_id=lambda r: (r.get("episode") or {}).get("episodeFileId", 0),
        matched=_sonarr_matched,
    ),
    "radarr": QueueAdapter(
        queue_params={"includeMovie": True, "includeUnknownMovieItems": True},
        files_path="/api/v3/moviefile",
        files_param="movieFileIds",
        file_id=lambda r: (r.get("movie") or {}).get("movieFileId", 0),
        matched=_radarr_matched,
    ),
}


def _is_stuck(record: dict) -> bool:
    return record.get("trackedDownloadStatus") in ("warning", "error") or record.get(
        "status"
    ) in ("warning", "failed")


def _quality(item: dict) -> str:
    name = ((item.get("quality") or {}).get("quality") or {}).get("name", "?")
    return f"{name}, score {item.get('customFormatScore', '?')}"


def _block_reasons(record: dict) -> list[str]:
    reasons = [record["errorMessage"]] if record.get("errorMessage") else []
    for status in record.get("statusMessages") or []:
        reasons += status.get("messages") or [status.get("title", "")]
    return list(dict.fromkeys(reasons))


def _print_download_files(inst: dict, adapter: QueueAdapter, download_id: str):
    """Print the files inside a finished download, as a manual import sees them."""
    try:
        files = _get(
            inst,
            "/api/v3/manualimport",
            params={"downloadId": download_id, "filterExistingFiles": False},
        )
    except click.ClickException as e:
        click.echo(f"    inside:  check failed: {e.message}")
        return
    if not files:
        click.echo("    inside:  no importable files")
    for f in files:
        name = f.get("relativePath") or f.get("path", "?")
        click.echo(f"    inside:  {name} ({f.get('size', 0) / 1e6:.0f} MB)")
        click.echo(f"             matched to {adapter.matched(f)}")
        for rejection in f.get("rejections") or []:
            click.echo(f"             rejected: {rejection.get('reason', '?')}")


def _print_stuck(
    inst: dict, adapter: QueueAdapter, records: list[dict], current: dict[int, dict]
):
    first = records[0]
    state = first.get("trackedDownloadState") or first.get("status")
    matched = ", ".join(dict.fromkeys(adapter.matched(r) for r in records))
    click.echo(f"\n  [{state}] {matched}")
    click.echo(f"    release: {first.get('title', '?')} ({_quality(first)})")
    click.echo(f"    added:   {first.get('added', '?')}, queue id {first['id']}")
    for reason in _block_reasons(first):
        click.echo(f"    reason:  {reason}")

    file_ids = dict.fromkeys(adapter.file_id(r) for r in records)
    files = [current[i] for i in file_ids if i in current]
    for f in files:
        click.echo(f"    current: {f['relativePath']} ({_quality(f)})")
    if not files:
        click.echo("    current: none")

    if first.get("status") == "completed" and first.get("downloadId"):
        _print_download_files(inst, adapter, first["downloadId"])


@cli.command("queue")
@INSTANCE_ARG
@ALL_OPT
@TYPE_OPT
def queue(instance, all_instances, type_filter):
    """Review the activity queue, detailing stuck items (read-only).

    A stuck item shows its block reason, the media it was matched to, the library
    file it would replace, and the files inside the download.
    """
    for inst in _targets(instance, all_instances, type_filter):
        adapter = QUEUE_ADAPTERS[inst["type"]]
        _banner(inst)
        page = _get(
            inst,
            "/api/v3/queue",
            params={"pageSize": 1000, **adapter.queue_params},
        )

        # A season pack has one record per episode, all sharing a download ID.
        downloads: dict[str | int, list[dict]] = {}
        for record in page["records"]:
            key = record.get("downloadId") or record["id"]
            downloads.setdefault(key, []).append(record)
        stuck = [d for d in downloads.values() if _is_stuck(d[0])]
        other = [d for d in downloads.values() if not _is_stuck(d[0])]

        click.echo(f"  {len(stuck)} stuck, {len(other)} other")
        if page["totalRecords"] > len(page["records"]):
            click.echo(
                f"  Showing {len(page['records'])} of {page['totalRecords']} records"
            )

        file_ids = {adapter.file_id(r) for d in stuck for r in d} - {0}
        current = {}
        if file_ids:
            files = _get(
                inst,
                adapter.files_path,
                params={adapter.files_param: sorted(file_ids)},
            )
            current = {f["id"]: f for f in files}

        for records in stuck:
            _print_stuck(inst, adapter, records, current)
        if other:
            click.echo()
        for records in other:
            first = records[0]
            click.echo(
                f"  [{first.get('status', '?')}] {adapter.matched(first)}: "
                f"{first.get('title', '?')}"
            )


# -- Indexer commands -------------------------------------------------------


@cli.group()
def indexer():
    """Indexer management commands."""


@indexer.command("list")
@INSTANCE_ARG
@ALL_OPT
@TYPE_OPT
def indexer_list(instance, all_instances, type_filter):
    """List indexers with seed settings."""
    for inst in _targets(instance, all_instances, type_filter):
        _banner(inst)
        for idx in _request(inst, "GET", "/api/v3/indexer") or []:
            name = idx.get("name", "?")
            idx_id = idx.get("id", "?")
            fields = {f["name"]: f.get("value") for f in idx.get("fields", [])}

            seed_ratio = fields.get("seedCriteria.seedRatio")
            seed_time = fields.get("seedCriteria.seedTime")
            pack_time = fields.get(
                "seedCriteria.seasonPackSeedTime",
                fields.get("seedCriteria.packSeedTime"),
            )

            def fmt(v):
                return v if v is not None else "(default)"

            click.echo(f"\n  [{idx_id}] {name}")
            click.echo(f"    seedRatio: {fmt(seed_ratio)}")
            click.echo(f"    seedTime: {fmt(seed_time)}")
            click.echo(f"    packTime: {fmt(pack_time)}")


@indexer.command("fix-seeds")
@INSTANCE_ARG
@ALL_OPT
@TYPE_OPT
@click.option("--dry-run", is_flag=True, help="Show changes without applying")
def indexer_fix_seeds(instance, all_instances, type_filter, dry_run):
    """Clear per-indexer seed ratio/time overrides (fall back to client defaults)."""
    seed_fields = {
        "seedCriteria.seedRatio",
        "seedCriteria.seedTime",
        "seedCriteria.seasonPackSeedTime",
        "seedCriteria.packSeedTime",
    }

    for inst in _targets(instance, all_instances, type_filter):
        _banner(inst)
        for idx in _request(inst, "GET", "/api/v3/indexer") or []:
            name = idx.get("name", "?")
            idx_id = idx.get("id", "?")
            changed = False

            for field in idx.get("fields", []):
                if field["name"] in seed_fields and field.get("value") is not None:
                    old = field["value"]
                    click.echo(
                        f"  [{idx_id}] {name}: {field['name']} = {old} -> (cleared)"
                    )
                    field["value"] = None
                    changed = True

            if changed and not dry_run:
                _request(inst, "PUT", f"/api/v3/indexer/{idx_id}", idx)
                click.echo(f"  [{idx_id}] {name}: updated")
            elif not changed:
                click.echo(f"  [{idx_id}] {name}: clean")


if __name__ == "__main__":
    cli()
