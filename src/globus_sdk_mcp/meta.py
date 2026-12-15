"""Meta-tools: list / describe / call for methods that are not registered as direct tools.

Calls are split by access level (call_read_method, call_write_method, call_destructive_method) so
MCP clients can approve each level separately, and each tool refuses methods of any other level.
"""

import difflib
import json
from typing import Annotated, Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import Field, ValidationError

from globus_sdk_mcp.catalog import CatalogEntry, input_schema, unknown_argument_hint
from globus_sdk_mcp.context import GlobusContext
from globus_sdk_mcp.core import invoke
from globus_sdk_mcp.spec import ACCESS_LEVELS, Access

LIST_TOOL = "list_methods"
DESCRIBE_TOOL = "describe_method"


def call_tool_name(level: str) -> str:
    """Name of the meta tool that runs methods of one access level. The warden resolver
    uses this too, so what is registered and what is guarded cannot drift apart."""
    return f"call_{level}_method"


_ANNOTATIONS: dict[Access, ToolAnnotations] = {
    "read": ToolAnnotations(read_only_hint=True),
    "write": ToolAnnotations(read_only_hint=False, destructive_hint=False),
    "destructive": ToolAnnotations(read_only_hint=False, destructive_hint=True),
}


def list_methods(
    entries: list[CatalogEntry], client: str | None, access: Access | None
) -> dict[str, Any]:
    """One line per method: `id [access]: summary`. Small enough to read whole."""
    if client and not any(e.client_cls.__name__ == client for e in entries):
        clients = sorted({e.client_cls.__name__ for e in entries})
        raise ToolError(f"Unknown client {client!r}. Available: {', '.join(clients)}.")
    chosen = [
        e
        for e in sorted(entries, key=lambda e: e.id)
        if client in (None, e.client_cls.__name__) and access in (None, e.spec.access)
    ]
    return {
        "count": len(chosen),
        "methods": [f"{e.id} [{e.spec.access}]: {e.spec.summary}" for e in chosen],
    }


def describe(entry: CatalogEntry) -> dict[str, Any]:
    return {
        "method": entry.id,
        "access": entry.spec.access,
        "call_with": call_tool_name(entry.spec.access),
        "description": entry.spec.description,
        "arguments_schema": input_schema(entry),
    }


def _format_validation_error(entry: CatalogEntry, e: ValidationError) -> str:
    problems = []
    for err in e.errors(include_url=False):
        loc = ".".join(str(p) for p in err["loc"]) or "arguments"
        msg = err["msg"]
        top = err["loc"][0] if err["loc"] else None
        if err["type"] == "extra_forbidden" and len(err["loc"]) == 1:
            msg = unknown_argument_hint(entry, str(top)) or msg
        problems.append(f"{loc}: {msg}")
    return (
        f"Invalid arguments for {entry.id}: {'; '.join(problems)}. "
        f"Expected schema: {json.dumps(input_schema(entry))}"
    )


def resolve(
    deferred: dict[str, CatalogEntry], catalog: dict[str, CatalogEntry], method: str
) -> CatalogEntry:
    if method in deferred:
        return deferred[method]
    if method in catalog:
        raise ToolError(f"{method} is already available as its own tool; call that tool directly.")
    close = difflib.get_close_matches(method, list(deferred), n=3, cutoff=0.5)
    hint = (
        f" Did you mean: {', '.join(close)}?"
        if close
        else " Use list_methods to see what is available."
    )
    raise ToolError(f"Unknown method {method!r}.{hint}")


def register_meta(
    mcp: MCPServer,
    catalog: dict[str, CatalogEntry],
    max_access: Access = "destructive",
) -> None:
    deferred = {e.id: e for e in catalog.values() if e.spec.expose == "deferred"}
    if not deferred:
        return
    entries = list(deferred.values())

    note = (
        f" This server only permits methods up to '{max_access}' access; methods that need more"
        " are disabled by server configuration and are not listed or callable."
        if max_access != "destructive"
        else ""
    )

    def list_methods_tool(
        client: Annotated[
            str | None, Field(description="Only this client, e.g. 'TransferClient'.")
        ] = None,
        access: Annotated[
            Access | None, Field(description="Only methods of this access level.")
        ] = None,
    ) -> dict[str, Any]:
        out = list_methods(entries, client, access)
        if note:
            out["note"] = note.strip()
        return out

    mcp.add_tool(
        list_methods_tool,
        name=LIST_TOOL,
        description=(
            f"List the {len(entries)} additional Globus SDK methods that are not listed as"
            " tools, one line each: id, access level (read, write, destructive) and summary."
            f" Follow up with describe_method.{note}"
        ),
        annotations=_ANNOTATIONS["read"],
    )

    def describe_method(
        method: Annotated[str, Field(description="A method id from list_methods.")],
    ) -> CallToolResult:
        # Compact JSON: the framework would pretty-print a returned dict, which nearly doubles the
        # size of a large schema. The same document is kept as structured content.
        doc = describe(resolve(deferred, catalog, method))
        text = json.dumps(doc, separators=(",", ":"))
        return CallToolResult(content=[TextContent(type="text", text=text)], structured_content=doc)

    mcp.add_tool(
        describe_method,
        name=DESCRIBE_TOOL,
        description=(
            "Get the full description and arguments JSON schema of a method found with"
            " list_methods, and which call_*_method tool runs it."
        ),
        annotations=_ANNOTATIONS["read"],
    )

    for level in (a for a in ACCESS_LEVELS if any(e.spec.access == a for e in entries)):
        mcp.add_tool(
            _call_tool(level, deferred, catalog),
            name=call_tool_name(level),
            description=(
                f"Run a '{level}' method found with list_methods. Only methods whose access"
                f" level is '{level}' are accepted. Check the schema with describe_method first."
            ),
            annotations=_ANNOTATIONS[level],
        )


def _call_tool(
    level: Access, deferred: dict[str, CatalogEntry], catalog: dict[str, CatalogEntry]
) -> Any:
    def call(
        method: Annotated[str, Field(description="A method id from list_methods.")],
        arguments: Annotated[
            dict[str, Any] | None, Field(description="Arguments matching describe_method's schema.")
        ] = None,
        *,
        ctx: Context[GlobusContext],
    ) -> dict[str, Any]:
        entry = resolve(deferred, catalog, method)
        if entry.spec.access != level:
            correct = call_tool_name(entry.spec.access)
            raise ToolError(f"{entry.id} has access '{entry.spec.access}'; use {correct}.")
        try:
            params = entry.input_model.model_validate(arguments or {})
        except ValidationError as e:
            raise ToolError(_format_validation_error(entry, e)) from e
        return invoke(ctx, entry, params)

    call.__name__ = call_tool_name(level)
    return call
