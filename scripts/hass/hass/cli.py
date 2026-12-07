"""Root CLI group with explicit subcommand registration."""

from __future__ import annotations

import click

from hass import (
    activity,
    area,
    attributes,
    call,
    config,
    dashboard,
    device,
    edit,
    energy,
    entity,
    history,
    info,
    integration,
    logs,
    orient,
    raw,
    repairs,
    services,
    states,
    stats,
    template,
    trigger,
    ws,
)
from hass._click import HelpfulGroup


@click.group(
    cls=HelpfulGroup,
    context_settings={"help_option_names": ["-h", "--help"]},
)
@click.version_option(version=__import__("hass").__version__, prog_name="hass")
def cli() -> None:
    """Home Assistant API wrapper."""


_COMMANDS = (
    activity,
    area,
    attributes,
    call,
    config,
    dashboard,
    device,
    edit,
    energy,
    entity,
    history,
    info,
    integration,
    logs,
    orient,
    raw,
    repairs,
    services,
    states,
    stats,
    template,
    trigger,
    ws,
)
for _module in _COMMANDS:
    cli.add_command(_module.cli, _module.__name__.rsplit(".", 1)[1])
