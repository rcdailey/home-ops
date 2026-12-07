"""Pull Home Assistant objects to YAML files, edit them as text, and push them back."""

from __future__ import annotations

import difflib
import json
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import click
import yaml

from hass import _lovelace as lv
from hass import _target as tg
from hass._errors import HassError, die


def _diff(old, new, label: str) -> str:
    """Unified YAML diff between two configs."""
    lines = difflib.unified_diff(
        lv.dump(old, as_json=False).splitlines(),
        lv.dump(new, as_json=False).splitlines(),
        fromfile=f"{label} (upstream)",
        tofile=f"{label} (file)",
        lineterm="",
        n=2,
    )
    return "\n".join(lines)


@click.group()
def cli() -> None:
    """Pull objects to local YAML files, edit them as text, and push them back.

    \b
    Workflow:
      hass edit pull dashboard            # writes a file and prints its path
      (edit the file with any text editor or file tool)
      hass edit push FILE --dry-run       # review the diff against upstream
      hass edit push FILE                 # write; refuses if upstream changed
    """


@cli.group("pull")
def pull_group() -> None:
    """Write an object to a local YAML file that `edit push` can send back."""


def _out_option(func):
    return click.option(
        "--out", "-o", "out", help=f"Output file (default: {tg.EDIT_DIR}/<slug>.yaml)"
    )(func)


def _write(target: tg.Target, out: str | None) -> None:
    config = target.fetch()
    if config is None:
        raise HassError(f"no such {target.label}")
    path = Path(out) if out else tg.EDIT_DIR / f"{target.slug}.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(tg.render(target, config, path))
    click.echo(f"pulled {target.label} -> {path}")


def _pull_stored(kind: str, help_text: str) -> None:
    """Register `pull <kind>` for a storage-mode automation, script, or scene."""
    target_cls = tg.STORED_CONFIGS[kind]

    @pull_group.command(kind, help=help_text)
    @click.argument("identifier")
    @_out_option
    def pull(identifier: str, out: str | None) -> None:
        _run(lambda: _write(target_cls.resolve(identifier), out))


_pull_stored("automation", "Pull an automation by entity_id or config id.")
_pull_stored("script", "Pull a script by entity_id or slug.")
_pull_stored("scene", "Pull a scene by entity_id or config id.")


@pull_group.command("dashboard")
@click.argument("url_path", required=False)
@_out_option
def pull_dashboard(url_path: str | None, out: str | None) -> None:
    """Pull a whole Lovelace dashboard (omit URL_PATH for Overview).

    Edit this to add, remove, or reorder views; pull a single view instead when
    only one view changes, so the file and its diffs stay small.
    """
    _run(lambda: _write(tg.DashboardTarget(url_path or ""), out))


@pull_group.command("view")
@click.argument("url_path", required=False)
@click.option("--view", "view_sel", required=True, help="View (title, path, or #index)")
@_out_option
def pull_view(url_path: str | None, view_sel: str, out: str | None) -> None:
    """Pull one Lovelace view (omit URL_PATH for Overview)."""
    _run(lambda: _write(tg.ViewTarget(url_path or "", view_sel), out))


@pull_group.command("entity")
@click.argument("entity_id")
@_out_option
def pull_entity(entity_id: str, out: str | None) -> None:
    """Pull an entity's registry settings (entity_id, name, icon, area, labels, ...).

    Changing `entity_id` renames the entity; null `name`/`icon` inherit the
    integration's defaults; `disabled_by`/`hidden_by` take `user` or null.
    """
    _run(lambda: _write(tg.EntityTarget(entity_id), out))


@pull_group.command("energy")
@_out_option
def pull_energy(out: str | None) -> None:
    """Pull the Energy dashboard preferences (sources and consumption entries)."""
    _run(lambda: _write(tg.EnergyTarget(), out))


@cli.command("push")
@click.argument("file", type=click.Path(exists=True, dir_okay=False))
@click.option("--dry-run", is_flag=True, help="Show the diff, do not write")
@click.option("--force", is_flag=True, help="Push even though upstream drifted")
@click.option("--json", "as_json", is_flag=True, help="Report as JSON")
def push_cmd(file: str, dry_run: bool, force: bool, as_json: bool) -> None:
    """Send a pulled file back to Home Assistant.

    After a successful push the file is rewritten with what Home Assistant
    stored and a fresh digest, so it can be edited and pushed again without
    re-pulling.
    """

    def go() -> None:
        path = Path(file)
        target, pulled_digest, body = tg.parse(path.read_text(), file)
        target.validate(body)
        upstream = target.fetch()
        if upstream is None:
            raise HassError(f"{target.label} no longer exists")

        drifted = tg.digest(upstream) != pulled_digest
        if drifted and not force:
            raise HassError(
                f"{target.label} changed upstream since it was pulled; "
                f"re-pull and reapply your edit, or push again with --force\n"
                + _diff(upstream, body, target.label)
            )

        diff = _diff(upstream, body, target.label)
        if not diff:
            _report(
                as_json,
                Outcome("noop", target, f"no changes: {target.label} matches {file}"),
            )
            return
        if dry_run:
            _report(
                as_json,
                Outcome(
                    "dry-run", target, f"dry-run: would update {target.label}", diff
                ),
            )
            return

        pushed = target.push(body)
        stored = pushed.target.fetch()
        normalized = ""
        if stored is not None:
            normalized = _diff(body, stored, target.label)
            path.write_text(tg.render(pushed.target, stored, path))
        _report(
            as_json,
            Outcome(
                "pushed",
                pushed.target,
                f"pushed {target.label}; {file} refreshed for further edits",
                diff,
                normalized,
                pushed.backup,
            ),
        )

    _run(go)


@dataclass(frozen=True)
class Outcome:
    """What a push did, for terse or JSON reporting."""

    status: str
    target: tg.Target
    message: str
    diff: str = ""
    normalized: str = ""
    backup: Path | None = None


def _report(as_json: bool, outcome: Outcome) -> None:
    """Print a push outcome, terse by default."""
    if as_json:
        click.echo(
            json.dumps(
                {
                    "status": outcome.status,
                    "target": outcome.target.label,
                    "diff": outcome.diff,
                    "normalized": outcome.normalized,
                    "backup": str(outcome.backup) if outcome.backup else None,
                },
                indent=2,
            )
        )
        return
    click.echo(outcome.message)
    if outcome.backup:
        click.echo(f"backup: {outcome.backup} (undo: hass dashboard restore FILE)")
    if outcome.diff:
        click.echo(outcome.diff)
    if outcome.normalized:
        click.echo("note: HA rewrote the stored config (file vs stored):")
        click.echo(outcome.normalized)


@cli.command("create")
@click.argument("kind", type=click.Choice(list(tg.STORED_CONFIGS)))
@click.argument("ref", required=False)
@click.option("--file", "-f", "src", required=True, help="Config YAML/JSON ('-' stdin)")
@click.option("--dry-run", is_flag=True, help="Validate and report, do not write")
def create_cmd(kind: str, ref: str | None, src: str, dry_run: bool) -> None:
    """Create an automation, script, or scene from a file.

    REF is the storage id: required for scripts (the slug, which becomes
    script.<slug>), generated when omitted for automations and scenes.
    """

    def go() -> None:
        target = tg.STORED_CONFIGS[kind].new(ref)
        text = sys.stdin.read() if src == "-" else Path(src).read_text()
        try:
            body = yaml.safe_load(text)
        except yaml.YAMLError as exc:
            raise HassError(f"{src} is not valid YAML/JSON: {exc}") from None
        if not isinstance(body, dict):
            raise HassError(f"{src} must contain a YAML/JSON mapping")
        if target.fetch() is not None:
            raise HassError(
                f"{target.label} already exists; use `hass edit pull`/`push`"
            )
        if dry_run:
            click.echo(f"dry-run: would create {target.label}")
            click.echo(lv.dump(body, as_json=False))
            return
        target.push(body)
        click.echo(f"created {target.label}")

    _run(go)


@cli.command("delete")
@click.argument("kind", type=click.Choice(list(tg.STORED_CONFIGS)))
@click.argument("identifier")
def delete_cmd(kind: str, identifier: str) -> None:
    """Delete an automation, script, or scene by entity_id or storage id."""

    def go() -> None:
        target = tg.STORED_CONFIGS[kind].resolve(identifier)
        config = target.fetch()
        if config is None:
            raise HassError(f"no such {target.label}")
        target.delete()
        alias = config.get("alias") or config.get("name") or ""
        click.echo(f"deleted {target.label} ('{alias}')")

    _run(go)


def _run(action: Callable[[], None]) -> None:
    """Run an action, converting domain errors into a clean exit."""
    try:
        action()
    except HassError as exc:
        die(str(exc))
    except OSError as exc:
        die(str(exc))
