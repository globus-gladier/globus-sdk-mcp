"""Tells the warden what a raw `tools/call` to this server will actually run.

The model sees direct tools by their method id, but deferred methods only as
`call_<access>_method(method=..., arguments=...)`. Policy, limits and audit need the real method,
so this unwraps it. Where it cannot (unknown method, bad arguments, wrong access level) it falls
back to the meta tool itself at its own access level: the handler will reject such a call without
running anything, and until then the warden still treats it as no safer than its tool claims.
"""

from collections.abc import Mapping
from typing import Any

from globus_aps_mcp_warden import Grant, Resolver, Resource, ToolCall
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import ValidationError

from globus_sdk_mcp.catalog import CatalogEntry
from globus_sdk_mcp.core import call_arguments
from globus_sdk_mcp.meta import DESCRIBE_TOOL, LIST_TOOL, call_tool_name, resolve
from globus_sdk_mcp.spec import ACCESS_LEVELS, GRANT_MARKS, ParamSpec

# What a call that creates something is checked as: only an `any` rule with that access allows it.
NEW = {
    "index": ("<new index>", "admin"),
    "compute_endpoint": ("<new compute endpoint>", "manage"),
    "function": ("<new function>", "manage"),
    "group": ("<new group>", "manage"),
}
# Stands in for the collection of a payload that can't be checked; no rule can list it.
UNCHECKED = "<a payload that can't be checked>"
DIRECT = "direct"
DEFERRED = "deferred"


def _unusable(access: str) -> Resource:
    """Stands in for a path that can't be read from the arguments. The warden refuses it, which
    is right: such a call fails validation and runs nothing, but nothing should assume that."""
    return Resource(collection="", path="", access=access, literal=False)


def _resource(p: ParamSpec, value: Any, arguments: Mapping[str, Any]) -> Resource | None:
    spec = p.resource
    assert spec is not None
    if value is None:
        return None  # an optional path that was not given
    collection = arguments.get(spec.collection)
    if not (isinstance(value, str) and isinstance(collection, str)):
        return _unusable(spec.access)
    return Resource(
        collection=collection,
        path=value,
        access=spec.access,
        literal=not (spec.globs and arguments.get(spec.globs)),
    )


def resources_for(entry: CatalogEntry, arguments: Mapping[str, Any]) -> tuple[Resource, ...]:
    """The paths a call to `entry` will read or write, from the parameters marked as resources.
    `arguments` is flat: extended parameters sit alongside the basic ones."""
    found: list[Resource | None] = []
    if entry.spec.unchecked:
        found.append(Resource(collection=UNCHECKED, path="", access="write", literal=False))
    for name, p in entry.spec.params.items():
        if p.items is not None:
            rows = arguments.get(name)
            if rows is None:
                continue
            if not isinstance(rows, list):
                found += [_unusable(ip.resource.access) for ip in p.items.values() if ip.resource]
                continue
            for row in rows:
                for item_name, ip in p.items.items():
                    if ip.resource is None:
                        continue
                    found.append(
                        _resource(ip, row.get(item_name), arguments)
                        if isinstance(row, Mapping)
                        else _unusable(ip.resource.access)
                    )
        elif p.resource is not None:
            found.append(_resource(p, arguments.get(name), arguments))
    return tuple(r for r in found if r is not None)


def flows_for(entry: CatalogEntry, arguments: Mapping[str, Any]) -> tuple[str, ...]:
    """The flows a call to `entry` will run or act on, from the parameters marked `flow`. A value
    that isn't a string becomes "", which no rule lists (and the call fails validation anyway)."""
    ids: list[str] = []
    for name, p in entry.spec.params.items():
        if p.flow:
            value = arguments.get(name)
            ids.append(value if isinstance(value, str) else "")
    return tuple(ids)


def grants_for(entry: CatalogEntry, arguments: Mapping[str, Any]) -> tuple[Grant, ...]:
    """The search indices, Compute endpoints and functions a call to `entry` uses, from the
    parameters marked with how they are used. A value that isn't a string becomes "", which no
    rule lists."""
    grants: list[Grant] = []
    if entry.spec.creates:
        new_id, access = NEW[entry.spec.creates]
        grants.append(Grant(entry.spec.creates, new_id, access))
    for name, p in entry.spec.params.items():
        for kind in GRANT_MARKS:
            if access := getattr(p, kind):
                value = arguments.get(name)
                grants.append(Grant(kind, value if isinstance(value, str) else "", access))
    return tuple(grants)


def _flat(arguments: Mapping[str, Any]) -> dict[str, Any]:
    """Raw arguments with `mcp_options.extended_params` lifted to the top level."""
    flat = dict(arguments)
    options = arguments.get("mcp_options")
    extended = options.get("extended_params") if isinstance(options, Mapping) else None
    if isinstance(extended, Mapping):
        flat |= extended
    return flat


def catalog_resolver(catalog: dict[str, CatalogEntry]) -> Resolver:
    deferred = {e.id: e for e in catalog.values() if e.spec.expose == "deferred"}
    direct = {e.id: e for e in catalog.values() if e.spec.expose == "direct"}
    call_tools = {call_tool_name(level): level for level in ACCESS_LEVELS}

    def for_entry(entry: CatalogEntry, arguments: Mapping[str, Any], via: str) -> ToolCall:
        try:
            normalized, _ = call_arguments(entry, entry.input_model.model_validate(arguments))
            effective = normalized
        except ValidationError:
            # The handler will reject these, so log what was sent; still read paths from it.
            normalized, effective = dict(arguments), _flat(arguments)
        return ToolCall(
            tool=entry.id,
            access=entry.spec.access,
            arguments=normalized,
            via=via,
            resources=resources_for(entry, effective),
            flows=flows_for(entry, effective),
            grants=grants_for(entry, effective),
        )

    async def resolver(name: str, arguments: Mapping[str, Any]) -> ToolCall | None:
        if entry := direct.get(name):
            return for_entry(entry, arguments, DIRECT)
        if name in (LIST_TOOL, DESCRIBE_TOOL):
            return ToolCall(tool=name, access="read", arguments=arguments, via=DIRECT)
        if level := call_tools.get(name):
            method = arguments.get("method")
            inner = arguments.get("arguments")
            try:
                entry = resolve(deferred, catalog, method if isinstance(method, str) else "")
            except ToolError:
                entry = None
            if entry is not None and isinstance(inner, Mapping | None):
                return for_entry(entry, inner or {}, DEFERRED)
            return ToolCall(tool=name, access=level, arguments=arguments, via=DIRECT)
        return None  # not a tool this server has, so nothing can run

    return resolver
