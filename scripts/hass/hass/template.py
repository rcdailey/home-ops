"""Render Jinja2 templates against HA state."""

from __future__ import annotations

import sys

import click

from hass._client import rest_call
from hass._errors import HassError, die


@click.command()
@click.argument("source")
def cli(source: str) -> None:
    """Render a Jinja2 template via the HA /api/template endpoint ('-' reads stdin).

    A template HA rejects exits non-zero with HA's own error message.
    """
    if source == "-":
        source = sys.stdin.read()
    try:
        click.echo(rest_call("POST", "template", {"template": source}))
    except HassError as exc:
        die(str(exc))
