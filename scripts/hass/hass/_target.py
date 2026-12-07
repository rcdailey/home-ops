"""Editable-object targets: identifier resolution, transport, and file headers.

An "editable object" is anything that can be pulled to a YAML file, edited as
text, and pushed back: a storage-mode automation, script, or scene; a whole
Lovelace dashboard or one of its views; an entity's registry settings; or the
Energy dashboard preferences. Each pulled file carries a comment header naming
its target and the digest of the upstream object at pull time, so a push needs
only the path and can refuse to overwrite a concurrent change.

Each kind is its own ``Target`` implementation; ``TARGETS`` maps the header's
kind to the class that rebuilds it, so shared edit code never branches on kind.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

import yaml

from hass import _lovelace as lv
from hass._client import Send, rest_call, rest_get, run_ws, ws_result
from hass._errors import HassError

EDIT_DIR = Path.home() / ".cache" / "hass" / "edit"


def digest(config: Any) -> str:
    """Content digest of a config, insensitive to key ordering."""
    body = json.dumps(config, sort_keys=True, default=str).encode()
    return "sha256:" + hashlib.sha256(body).hexdigest()


def _ws(payload: dict) -> Any:
    """Send one WebSocket command and return its result, raising on failure."""

    async def handler(send: Send) -> Any:
        return await ws_result(send, payload)

    return run_ws(handler)


def resolve_config_id(kind: str, identifier: str) -> str:
    """Resolve an automation or scene entity_id to its storage id (ids pass through)."""
    if not identifier.startswith(f"{kind}."):
        return identifier
    state = rest_get(f"states/{identifier}")
    if state is None:
        raise HassError(f"entity not found: {identifier}")
    config_id = state.get("attributes", {}).get("id", "")
    if not config_id:
        raise HassError(
            f"{identifier} has no config id; only storage-mode {kind}s are editable"
        )
    return str(config_id)


def _registry_unique_id(entity_id: str) -> str | None:
    """A script's registry ``unique_id`` is its YAML slug under ``script:``."""
    try:
        entry = _ws({"type": "config/entity_registry/get", "entity_id": entity_id})
    except HassError:
        return None
    return entry.get("unique_id")


def resolve_script_slug(identifier: str) -> str:
    """Resolve a script entity_id or slug to the slug its config is stored under.

    A customized entity_id diverges from the slug, so the registry is consulted
    as a fallback; candidates are probed against the config endpoint.
    """
    candidates = [identifier.removeprefix("script.")]
    if identifier.startswith("script."):
        resolved = _registry_unique_id(identifier)
        if resolved and resolved not in candidates:
            candidates.append(resolved)
    for slug in candidates:
        if rest_get(f"config/script/config/{slug}") is not None:
            return slug
    raise HassError(
        f"script config not found for {identifier} (tried: {', '.join(candidates)})"
    )


@dataclass(frozen=True)
class Pushed:
    """Outcome of a push: where the object now lives and any pre-write backup.

    ``target`` can differ from the pushed one when the edit changed the
    object's address (a renamed entity_id, a retitled view).
    """

    target: Target
    backup: Path | None = None


class Target(ABC):
    """An addressable editable object; one subclass per kind."""

    kind: ClassVar[str]

    @property
    @abstractmethod
    def label(self) -> str:
        """Human-readable identity used in messages."""

    @abstractmethod
    def identity(self) -> dict[str, str]:
        """Header fields, besides kind and digest, that rebuild this target."""

    @classmethod
    @abstractmethod
    def from_identity(cls, fields: dict[str, str]) -> Target:
        """Rebuild a target from parsed header fields; raise if any are missing."""

    @abstractmethod
    def fetch(self) -> dict | None:
        """Current upstream object, or None if it does not exist."""

    @abstractmethod
    def push(self, body: dict) -> Pushed:
        """Replace the upstream object with ``body``."""

    def validate(self, body: dict) -> None:
        """Reject a body the push would refuse, so a dry-run reports it too."""

    @property
    def slug(self) -> str:
        """Filesystem-safe basename for the pulled file."""
        joined = "-".join([self.kind, *self.identity().values()])
        return re.sub(r"[^A-Za-z0-9_.-]+", "-", joined).strip("-").lower()


def _require(fields: dict[str, str], *names: str) -> list[str]:
    missing = [n for n in names if not fields.get(n)]
    if missing:
        raise HassError(f"header is missing {', '.join(missing)}: {_HEADER_HELP}")
    return [fields[n] for n in names]


@dataclass(frozen=True)
class StoredConfigTarget(Target):
    """A storage-mode automation, script, or scene behind ``config/<kind>/config``.

    These are the only kinds that can be created and deleted from a file;
    ``resolve`` maps a user-supplied identifier to the id HA stores them under.
    """

    ref: str

    @property
    def label(self) -> str:
        return f"{self.kind} {self.ref}"

    def identity(self) -> dict[str, str]:
        return {"ref": self.ref}

    @classmethod
    def from_identity(cls, fields: dict[str, str]) -> Target:
        return cls(*_require(fields, "ref"))

    @classmethod
    @abstractmethod
    def resolve(cls, identifier: str) -> StoredConfigTarget:
        """Address an existing object by entity_id or storage id."""

    @classmethod
    def new(cls, ref: str | None) -> StoredConfigTarget:
        """Address an object about to be created; HA accepts any unique id."""
        return cls(ref or uuid.uuid4().hex)

    @property
    def _path(self) -> str:
        return f"config/{self.kind}/config/{self.ref}"

    def fetch(self) -> dict | None:
        return rest_get(self._path)

    def push(self, body: dict) -> Pushed:
        rest_call("POST", self._path, body)
        return Pushed(self)

    def delete(self) -> None:
        rest_call("DELETE", self._path)


@dataclass(frozen=True)
class AutomationTarget(StoredConfigTarget):
    kind: ClassVar[str] = "automation"

    @classmethod
    def resolve(cls, identifier: str) -> StoredConfigTarget:
        return cls(resolve_config_id(cls.kind, identifier))


@dataclass(frozen=True)
class SceneTarget(StoredConfigTarget):
    kind: ClassVar[str] = "scene"

    @classmethod
    def resolve(cls, identifier: str) -> StoredConfigTarget:
        return cls(resolve_config_id(cls.kind, identifier))


@dataclass(frozen=True)
class ScriptTarget(StoredConfigTarget):
    kind: ClassVar[str] = "script"

    @classmethod
    def resolve(cls, identifier: str) -> StoredConfigTarget:
        return cls(resolve_script_slug(identifier))

    @classmethod
    def new(cls, ref: str | None) -> StoredConfigTarget:
        """A script's storage id is its slug and becomes its entity_id, so it is required."""
        if not ref:
            raise HassError("scripts need REF, the slug the script is stored under")
        return cls(ref)


def _dashboard_name(url_path: str) -> str:
    return url_path or "overview"


@dataclass(frozen=True)
class DashboardTarget(Target):
    """A whole storage-mode Lovelace dashboard (empty url_path = Overview).

    Pushing backs up the replaced config first, like the card commands do, so
    `hass dashboard restore` can undo it.
    """

    url_path: str
    kind: ClassVar[str] = "dashboard"

    @property
    def label(self) -> str:
        return f"dashboard {_dashboard_name(self.url_path)}"

    def identity(self) -> dict[str, str]:
        return {"ref": self.url_path}

    @property
    def slug(self) -> str:
        return f"dashboard-{_dashboard_name(self.url_path)}"

    @classmethod
    def from_identity(cls, fields: dict[str, str]) -> Target:
        return cls(fields.get("ref", ""))

    def fetch(self) -> dict | None:
        async def handler(send: Send) -> dict:
            return await lv.fetch_config(send, self.url_path or None)

        return run_ws(handler)

    def push(self, body: dict) -> Pushed:
        async def handler(send: Send) -> Path:
            current = await lv.fetch_config(send, self.url_path or None)
            backup = lv.write_backup(self.url_path or None, current)
            await lv.save_config(send, self.url_path or None, body)
            return backup

        return Pushed(self, run_ws(handler))


@dataclass(frozen=True)
class ViewTarget(Target):
    """One view of a storage-mode dashboard, addressed by title, path, or #index.

    Views have no stable id, so an unresolvable selector raises with the
    candidate list rather than reporting absence.
    """

    url_path: str
    view: str
    kind: ClassVar[str] = "view"

    @property
    def label(self) -> str:
        return f"view '{self.view}' on dashboard {_dashboard_name(self.url_path)}"

    def identity(self) -> dict[str, str]:
        return {"ref": self.url_path, "view": self.view}

    @property
    def slug(self) -> str:
        joined = f"view-{_dashboard_name(self.url_path)}-{self.view}"
        return re.sub(r"[^A-Za-z0-9_.-]+", "-", joined).strip("-").lower()

    @classmethod
    def from_identity(cls, fields: dict[str, str]) -> Target:
        (view,) = _require(fields, "view")
        return cls(fields.get("ref", ""), view)

    def fetch(self) -> dict | None:
        async def handler(send: Send) -> dict:
            config = await lv.fetch_config(send, self.url_path or None)
            return lv.resolve_view(config, self.view)[1]

        return run_ws(handler)

    def push(self, body: dict) -> Pushed:
        async def handler(send: Send) -> Pushed:
            config = await lv.fetch_config(send, self.url_path or None)
            idx, _ = lv.resolve_view(config, self.view)
            backup = lv.write_backup(self.url_path or None, config)
            updated = copy.deepcopy(config)
            updated["views"][idx] = body
            await lv.save_config(send, self.url_path or None, updated)
            # A retitled view no longer answers to its old selector; its index does.
            try:
                still_resolves = lv.resolve_view(updated, self.view)[0] == idx
            except HassError:
                still_resolves = False
            selector = self.view if still_resolves else f"#{idx}"
            return Pushed(ViewTarget(self.url_path, selector), backup)

        return run_ws(handler)


# Registry fields an edit may change; everything else in the entry is owned by
# the integration. `entity_id` maps to the update command's `new_entity_id`.
_ENTITY_FIELDS = (
    "entity_id",
    "name",
    "icon",
    "area_id",
    "labels",
    "aliases",
    "hidden_by",
    "disabled_by",
)


@dataclass(frozen=True)
class EntityTarget(Target):
    """The user-editable settings of one entity registry entry."""

    entity_id: str
    kind: ClassVar[str] = "entity"

    @property
    def label(self) -> str:
        return f"entity {self.entity_id}"

    def identity(self) -> dict[str, str]:
        return {"ref": self.entity_id}

    @classmethod
    def from_identity(cls, fields: dict[str, str]) -> Target:
        return cls(*_require(fields, "ref"))

    def fetch(self) -> dict | None:
        try:
            entry = _ws(
                {"type": "config/entity_registry/get", "entity_id": self.entity_id}
            )
        except HassError:
            return None
        return {key: entry.get(key) for key in _ENTITY_FIELDS}

    def validate(self, body: dict) -> None:
        unknown = sorted(set(body) - set(_ENTITY_FIELDS))
        if unknown:
            raise HassError(
                f"not editable: {', '.join(unknown)}; "
                f"editable fields: {', '.join(_ENTITY_FIELDS)}"
            )

    def push(self, body: dict) -> Pushed:
        self.validate(body)
        current = self.fetch() or {}
        payload: dict = {
            "type": "config/entity_registry/update",
            "entity_id": self.entity_id,
        }
        for key, value in body.items():
            if value != current.get(key):
                payload["new_entity_id" if key == "entity_id" else key] = value
        result = _ws(payload)
        return Pushed(EntityTarget(result["entity_entry"]["entity_id"]))


@dataclass(frozen=True)
class EnergyTarget(Target):
    """The Energy dashboard preferences (sources and consumption entries)."""

    kind: ClassVar[str] = "energy"

    @property
    def label(self) -> str:
        return "energy preferences"

    def identity(self) -> dict[str, str]:
        return {}

    @classmethod
    def from_identity(cls, fields: dict[str, str]) -> Target:
        return cls()

    def fetch(self) -> dict | None:
        return _ws({"type": "energy/get_prefs"})

    def push(self, body: dict) -> Pushed:
        _ws({**body, "type": "energy/save_prefs"})
        return Pushed(self)


TARGETS: dict[str, type[Target]] = {
    cls.kind: cls
    for cls in (
        AutomationTarget,
        ScriptTarget,
        SceneTarget,
        DashboardTarget,
        ViewTarget,
        EntityTarget,
        EnergyTarget,
    )
}

STORED_CONFIGS: dict[str, type[StoredConfigTarget]] = {
    cls.kind: cls for cls in (AutomationTarget, ScriptTarget, SceneTarget)
}

HEADER_KEY = re.compile(r"^\s*#\s*hass-edit-([a-z]+)\s*:\s*(.*?)\s*$")

_HEADER_HELP = (
    "the file must keep the '# hass-edit-*' header written by `hass edit pull`; "
    "re-pull to restore it"
)


def render(target: Target, config: Any, path: Path) -> str:
    """Serialize a pulled object as a self-describing YAML file."""
    lines = [f"# hass-edit-kind: {target.kind}"]
    lines += [f"# hass-edit-{key}: {value}" for key, value in target.identity().items()]
    lines += [
        f"# hass-edit-digest: {digest(config)}",
        f"# Edit below, then: hass.sh edit push {path}",
        "",
        lv.dump(config, as_json=False),
        "",
    ]
    return "\n".join(lines)


def parse(text: str, source: str) -> tuple[Target, str, dict]:
    """Parse a pulled file into its target, pull-time digest, and edited body."""
    fields = {}
    for line in text.splitlines():
        match = HEADER_KEY.match(line)
        if match:
            fields[match.group(1)] = match.group(2)

    if not fields:
        raise HassError(f"{source} has no hass-edit header: {_HEADER_HELP}")
    missing = [k for k in ("kind", "digest") if not fields.get(k)]
    if missing:
        raise HassError(
            f"{source} header is missing {', '.join(missing)}: {_HEADER_HELP}"
        )
    kind = fields["kind"]
    if kind not in TARGETS:
        raise HassError(
            f"{source} header has unknown kind '{kind}'; "
            f"expected one of {', '.join(TARGETS)}"
        )
    try:
        target = TARGETS[kind].from_identity(fields)
    except HassError as exc:
        raise HassError(f"{source} {exc}") from None

    try:
        body = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise HassError(f"{source} is not valid YAML: {exc}") from None
    if not isinstance(body, dict):
        raise HassError(
            f"{source} body must be a YAML mapping, got {type(body).__name__}"
        )
    return target, fields["digest"], body
