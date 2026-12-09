"""Expose catalog entries to MCP."""

import inspect
from collections.abc import Callable
from typing import Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.types import ToolAnnotations

from globus_sdk_mcp.catalog import CatalogEntry
from globus_sdk_mcp.context import GlobusContext
from globus_sdk_mcp.core import invoke


def mcp_name(entry: CatalogEntry) -> str:
    """The name clients see for a direct tool. Kept separate from the canonical entry id so it
    can be sanitized later if a client rejects dots."""
    return entry.id


def tool_annotations(entry: CatalogEntry) -> ToolAnnotations:
    access = entry.spec.access
    return ToolAnnotations(
        read_only_hint=access == "read", destructive_hint=access == "destructive"
    )


def direct_tool(entry: CatalogEntry) -> Callable[..., dict[str, Any]]:
    """A function whose signature (and so JSON schema) is derived from the entry's input fields."""

    def run(**kwargs: Any) -> dict[str, Any]:
        ctx: Context[GlobusContext] = kwargs.pop("ctx")
        return invoke(ctx, entry, entry.input_model(**kwargs))

    parameters = [
        inspect.Parameter(
            name,
            inspect.Parameter.KEYWORD_ONLY,
            annotation=annotation,
            default=inspect.Parameter.empty if default is ... else default,
        )
        for name, (annotation, default) in entry.fields.items()
    ]
    parameters.append(
        inspect.Parameter("ctx", inspect.Parameter.KEYWORD_ONLY, annotation=Context[GlobusContext])
    )
    run.__signature__ = inspect.Signature(  # type: ignore[attr-defined]
        parameters, return_annotation=dict[str, Any]
    )
    run.__annotations__ = {p.name: p.annotation for p in parameters} | {"return": dict[str, Any]}
    run.__name__ = mcp_name(entry)
    run.__doc__ = entry.spec.description
    return run


def register_direct(mcp: MCPServer, catalog: dict[str, CatalogEntry]) -> None:
    for entry in catalog.values():
        if entry.spec.expose == "direct":
            mcp.add_tool(
                direct_tool(entry),
                name=mcp_name(entry),
                description=entry.spec.description,
                annotations=tool_annotations(entry),
            )
