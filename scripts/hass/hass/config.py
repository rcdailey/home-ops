"""Get automation/script configuration."""

from __future__ import annotations

import click

from hass import _target as tg
from hass._client import print_json
from hass._errors import HassError, die


@click.group()
def cli() -> None:
    """Get automation, script, or scene configuration (as JSON).

    Use `hass edit pull`/`push` to change a config; this is read-only.
    """


def _register(kind: str) -> None:
    """Register a read-only `config <kind>` command for a storage-mode config."""
    target_cls = tg.STORED_CONFIGS[kind]

    @cli.command(kind, help=f"Fetch {kind} config by entity_id or storage id.")
    @click.argument("identifier")
    def show(identifier: str) -> None:
        try:
            target = target_cls.resolve(identifier)
            config = target.fetch()
            if config is None:
                raise HassError(f"no such {target.label}")
        except HassError as exc:
            die(str(exc))
        print_json(config)


for _kind in tg.STORED_CONFIGS:
    _register(_kind)
