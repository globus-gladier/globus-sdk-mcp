"""Expose catalog entries to MCP."""

import inspect
from collections.abc import Callable
from typing import Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.utilities.func_metadata import ArgModelBase
from mcp.types import ToolAnnotations
from pydantic import ConfigDict, model_validator

from globus_sdk_mcp.catalog import CatalogEntry, strip_titles, unknown_argument_hint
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


def _strict_arg_model(entry: CatalogEntry, base: type[ArgModelBase]) -> type[ArgModelBase]:
    """MCP's own argument model silently drops unknown keys. Reject them instead, so a hidden
    extended parameter passed at the top level is an error and not a no-op."""

    class StrictArgs(base):  # type: ignore[valid-type, misc]
        model_config = ConfigDict(extra="forbid", arbitrary_types_allowed=True)

        @model_validator(mode="before")
        @classmethod
        def _hint_for_extended_params(cls, data: Any) -> Any:
            if isinstance(data, dict):
                for key in data:
                    if hint := unknown_argument_hint(entry, key):
                        raise ValueError(hint)
            return data

    return StrictArgs


def _make_strict(mcp: MCPServer, entry: CatalogEntry) -> None:
    tool = mcp._tool_manager.get_tool(mcp_name(entry))
    if tool is None:  # pragma: no cover - guards against an MCP SDK change
        raise RuntimeError(f"{mcp_name(entry)} was not registered")
    tool.fn_metadata.arg_model = _strict_arg_model(entry, tool.fn_metadata.arg_model)
    tool.parameters = strip_titles(tool.parameters)
    tool.parameters["additionalProperties"] = False


def register_direct(mcp: MCPServer, catalog: dict[str, CatalogEntry]) -> None:
    for entry in catalog.values():
        if entry.spec.expose == "direct":
            mcp.add_tool(
                direct_tool(entry),
                name=mcp_name(entry),
                description=entry.spec.description,
                annotations=tool_annotations(entry),
            )
            _make_strict(mcp, entry)
