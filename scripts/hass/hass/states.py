"""List entity states."""

from __future__ import annotations

from fnmatch import fnmatchcase

import click
from homeassistant_api.errors import EndpointNotFoundError

from hass._client import DEFAULT_LIMIT, get_client, print_json
from hass._errors import die


@click.command()
@click.argument("targets", nargs=-1)
@click.option("-n", "limit", type=int, help=f"Limit results (default: {DEFAULT_LIMIT})")
@click.option("--all", "no_limit", is_flag=True, help="No limit")
def cli(targets: tuple[str, ...], limit: int | None, no_limit: bool) -> None:
    """List entities. No args: domain summary. One domain: list. Entity IDs: details.

    A single glob pattern (e.g. 'sensor.*temp*') lists matching entities like a domain.
    Entity details are always a JSON list, one object per requested entity.
    """
    with get_client() as client:
        pattern = (
            targets[0]
            if len(targets) == 1 and any(c in targets[0] for c in "*?[")
            else None
        )
        entity_targets = [] if pattern else [t for t in targets if "." in t]
        # All targets are entity_ids -> return per-entity details
        if entity_targets and len(entity_targets) == len(targets):
            results = []
            for t in entity_targets:
                try:
                    state = client.get_state(entity_id=t)
                except EndpointNotFoundError:
                    die(f"Entity not found: {t} (search with a glob like '*{t}*')")
                results.append(state.model_dump())
            print_json(results)
            return

        if len(targets) > 1:
            die("mixing domain filter with entity_ids is not supported")

        states = client.get_states()
        if targets:
            match = pattern or f"{targets[0]}.*"
            filtered = [
                {
                    "entity_id": s.entity_id,
                    "state": s.state,
                    "name": s.attributes.get("friendly_name", ""),
                }
                for s in states
                if fnmatchcase(s.entity_id, match)
            ]
            cap = None if no_limit else (limit or DEFAULT_LIMIT)
            if cap:
                filtered = filtered[:cap]
            print_json(filtered)
            return

        # No args: domain summary
        domains: dict[str, int] = {}
        for s in states:
            d = s.entity_id.split(".")[0]
            domains[d] = domains.get(d, 0) + 1
        print_json(
            sorted(
                [{"domain": d, "count": c} for d, c in domains.items()],
                key=lambda x: -x["count"],
            )
        )
