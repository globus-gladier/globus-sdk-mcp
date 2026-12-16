"""Prints what a configuration permits, without starting the server.

For every method the server would offer, it shows the access level, whether the warden asks for
approval or rate limits it, and which resources the call can touch (collection paths, flows,
indices, Compute endpoints, functions, groups, GCS hosts) next to the rules that allow them. It
reads the same catalog and warden config the server does, so the answer matches what a call is
judged by.
"""

from globus_aps_mcp_warden import Warden
from globus_aps_mcp_warden.config import ANY, GRANT_KINDS, ResourceRule

from globus_sdk_mcp.catalog import CatalogEntry
from globus_sdk_mcp.meta import DESCRIBE_TOOL, LIST_TOOL
from globus_sdk_mcp.resolver import NEW
from globus_sdk_mcp.spec import GRANT_MARKS, ParamSpec

LABELS = {
    "index": "search index",
    "compute_endpoint": "Compute endpoint",
    "function": "Compute function",
    "group": "group",
    "gcs_endpoint": "GCS host",
}


def _label(rule: ResourceRule) -> str:
    """The rule's resource, as "Name (id)" when the rule has a name."""
    value = str(getattr(rule, rule.kind))
    return f"{rule.name} ({value})" if rule.name else value


def _params(entry: CatalogEntry) -> list[ParamSpec]:
    found: list[ParamSpec] = []
    for p in entry.spec.params.values():
        found.append(p)
        found.extend((p.items or {}).values())
    return found


def _needs(entry: CatalogEntry) -> dict[str, set[str]]:
    """What a call can touch: kind ("collection", "flow", "index", ...) -> access levels."""
    needs: dict[str, set[str]] = {}
    for p in _params(entry):
        if p.resource:
            needs.setdefault("collection", set()).add(p.resource.access)
        if p.flow:
            needs.setdefault("flow", set()).add("run")
        for kind in GRANT_MARKS:
            if access := getattr(p, kind):
                needs.setdefault(kind, set()).add(access)
    if entry.spec.creates:
        needs.setdefault(entry.spec.creates, set()).add(NEW[entry.spec.creates][1])
    return needs


def _grant_lines(rules: list[ResourceRule], kind: str, levels: set[str]) -> list[str]:
    lines = []
    for level in sorted(levels):
        ids = [_label(r) for r in rules if r.kind == kind and level in r.access]
        lines.append(f"{level}: {', '.join(ids) if ids else 'nothing is permitted'}")
    return lines


def _resource_lines(entry: CatalogEntry, warden: Warden) -> list[str]:
    rules = warden.config.resources
    if rules is None:
        return []
    if entry.spec.unchecked:
        return ["refused: its payload can't be checked against resource rules"]
    lines = []
    for kind, levels in sorted(_needs(entry).items()):
        if kind == "collection":
            for level in sorted(levels):
                where = [
                    f"{_label(r)}: {', '.join(r.read if level == 'read' else r.write)}"
                    for r in rules
                    if r.kind == "collection" and (r.read if level == "read" else r.write)
                ]
                lines.append(f"collections, {level}: " + ("; ".join(where) or "none permitted"))
        elif kind == "flow":
            ids = [_label(r) for r in rules if r.kind == "flow"]
            lines.append("flows run: " + (", ".join(ids) or "none permitted"))
        else:
            creates = entry.spec.creates == kind
            label = LABELS[kind]
            for line in _grant_lines(rules, kind, levels):
                note = f" (creating one needs '{ANY}')" if creates and kind in NEW else ""
                lines.append(f"{label}, {line}{note}")
    return lines


def permissions_report(
    catalog: dict[str, CatalogEntry], warden: Warden, ceiling: str, services: list[str]
) -> str:
    """The permissions report for the methods in `catalog` (already filtered to what's visible)."""
    cfg = warden.config
    out = [
        f"Services: {', '.join(services) or '(none)'}",
        f"Access ceiling: {ceiling}",
    ]
    if cfg.resources is None:
        out.append("Resources: not restricted (no 'resources' section)")
    else:
        out.append(f"Resources: restricted ({len(cfg.resources)} rule(s))")
    if cfg.audit:
        out.append(f"Audit: {cfg.audit.file or 'stderr'}")
    else:
        out.append("Audit: off")
    if cfg.rate_limits:
        out.append("Rate limits:")
        for i, r in enumerate(cfg.rate_limits):
            what = " ".join([*r.access, *r.tools]) or "*"
            out.append(f"  [{i}] {r.limit} calls per {r.per:g}s, shared by: {what}")
    out.append("")

    entries = sorted(catalog.values(), key=lambda e: e.id)
    meta = [t for t in (LIST_TOOL, DESCRIBE_TOOL) if warden.visible(t, "read")]
    out.append(f"{len(entries)} permitted method(s)" + (f" and {', '.join(meta)}" if meta else ""))
    for level in ("read", "write", "destructive"):
        group = [e for e in entries if e.spec.access == level]
        if not group:
            continue
        out.append("")
        out.append(f"== {level} ({len(group)}) ==")
        for e in group:
            out.append(f"{e.id}  [{e.spec.expose}]")
            notes = [
                f"approval required (require_approval[{i}])"
                for i, r in enumerate(cfg.require_approval)
                if r.matches(e.id, level)
            ][:1]
            notes += [
                f"rate limit rate_limits[{i}]: {r.limit}/{r.per:g}s"
                for i, r in enumerate(cfg.rate_limits)
                if r.matches(e.id, level)
            ]
            notes += _resource_lines(e, warden)
            out.extend(f"    {n}" for n in notes)
    if cfg.resources is not None:
        out.append("")
        out.append("Resource rules:")
        for i, rule in enumerate(cfg.resources):
            out.append(f"  [{i}] {rule.kind}: {_label(rule)}" + _rule_detail(rule))
    return "\n".join(out)


def _rule_detail(r: ResourceRule) -> str:
    if r.kind == "collection":
        parts = [
            f"read {', '.join(r.read)}" if r.read else "",
            f"write {', '.join(r.write)}" if r.write else "",
        ]
        return "  " + "; ".join(p for p in parts if p)
    if r.kind in GRANT_KINDS:
        return f"  access: {', '.join(r.access)}"
    return ""
