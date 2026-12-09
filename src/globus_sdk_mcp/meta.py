"""Meta-tools: search / describe / call for methods that are not registered as direct tools.

Calls are split by access level (call_read_method, call_write_method, call_destructive_method) so
MCP clients can approve each level separately, and each tool refuses methods of any other level.
"""

import difflib
import json
import re
from typing import Annotated, Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field, ValidationError

from globus_sdk_mcp.catalog import MCP_OPTIONS, CatalogEntry
from globus_sdk_mcp.context import GlobusContext
from globus_sdk_mcp.core import invoke
from globus_sdk_mcp.spec import ACCESS_LEVELS, Access

_ANNOTATIONS: dict[Access, ToolAnnotations] = {
    "read": ToolAnnotations(read_only_hint=True),
    "write": ToolAnnotations(read_only_hint=False, destructive_hint=False),
    "destructive": ToolAnnotations(read_only_hint=False, destructive_hint=True),
}


def _stem(token: str) -> str:
    return token[:-1] if len(token) > 3 and token.endswith("s") else token


def _tokens(text: str) -> list[str]:
    return [_stem(t) for t in re.findall(r"[a-z0-9]+", text.lower())]


def _score(entry: CatalogEntry, query: list[str]) -> int:
    name = _tokens(entry.method)
    summary = _tokens(entry.spec.summary) + _tokens(" ".join(entry.spec.keywords))
    rest = _tokens(entry.spec.description) + [t for p in entry.spec.params for t in _tokens(p)]
    score = 0
    for q in query:
        if q in name:
            score += 3
        elif any(q in t for t in name):
            score += 2
        if q in summary:
            score += 2
        if q in rest:
            score += 1
    return score


def search(
    entries: list[CatalogEntry], query: str, access: Access | None, limit: int
) -> dict[str, Any]:
    q = _tokens(query)
    scored = [(_score(e, q) if q else 1, e) for e in entries if access in (None, e.spec.access)]
    matches = sorted(((s, e) for s, e in scored if s > 0), key=lambda se: (-se[0], se[1].id))
    return {
        "total_matches": len(matches),
        "results": [
            {"method": e.id, "access": e.spec.access, "summary": e.spec.summary}
            for _, e in matches[:limit]
        ],
    }


def describe(entry: CatalogEntry) -> dict[str, Any]:
    return {
        "method": entry.id,
        "access": entry.spec.access,
        "call_with": f"call_{entry.spec.access}_method",
        "description": entry.spec.description,
        "arguments_schema": entry.input_model.model_json_schema(),
    }


def _format_validation_error(entry: CatalogEntry, e: ValidationError) -> str:
    problems = []
    for err in e.errors(include_url=False):
        loc = ".".join(str(p) for p in err["loc"]) or "arguments"
        msg = err["msg"]
        top = err["loc"][0] if err["loc"] else None
        param = entry.spec.params.get(str(top))
        if err["type"] == "extra_forbidden" and len(err["loc"]) == 1 and param and param.extended:
            msg = f"is an extended parameter; pass it as {MCP_OPTIONS}.extended_params.{top}"
        problems.append(f"{loc}: {msg}")
    return (
        f"Invalid arguments for {entry.id}: {'; '.join(problems)}. "
        f"Expected schema: {json.dumps(entry.input_model.model_json_schema())}"
    )


def resolve(
    deferred: dict[str, CatalogEntry], catalog: dict[str, CatalogEntry], method: str
) -> CatalogEntry:
    if method in deferred:
        return deferred[method]
    if method in catalog:
        raise ToolError(f"{method} is already available as its own tool; call that tool directly.")
    close = difflib.get_close_matches(method, list(deferred), n=3, cutoff=0.5)
    hint = f" Did you mean: {', '.join(close)}?" if close else " Use search_methods to find it."
    raise ToolError(f"Unknown method {method!r}.{hint}")


def register_meta(mcp: MCPServer, catalog: dict[str, CatalogEntry]) -> None:
    deferred = {e.id: e for e in catalog.values() if e.spec.expose == "deferred"}
    if not deferred:
        return
    entries = list(deferred.values())

    def search_methods(
        query: Annotated[
            str, Field(description="Keywords, e.g. 'cancel task' or 'create folder'.")
        ] = "",
        access: Annotated[
            Access | None, Field(description="Only return methods of this level.")
        ] = None,
        limit: Annotated[int, Field(ge=1, le=50)] = 10,
    ) -> dict[str, Any]:
        return search(entries, query, access, limit)

    mcp.add_tool(
        search_methods,
        description=(
            f"Search {len(entries)} additional Globus SDK methods that are not listed as tools."
            " Returns method ids with a one-line summary and access level (read, write,"
            " destructive). Follow up with describe_method."
        ),
        annotations=_ANNOTATIONS["read"],
    )

    def describe_method(
        method: Annotated[str, Field(description="A method id from search_methods.")],
    ) -> dict[str, Any]:
        return describe(resolve(deferred, catalog, method))

    mcp.add_tool(
        describe_method,
        description=(
            "Get the full description and arguments JSON schema of a method found with"
            " search_methods, and which call_*_method tool runs it."
        ),
        annotations=_ANNOTATIONS["read"],
    )

    for level in (a for a in ACCESS_LEVELS if any(e.spec.access == a for e in entries)):
        mcp.add_tool(
            _call_tool(level, deferred, catalog),
            name=f"call_{level}_method",
            description=(
                f"Run a '{level}' method found with search_methods. Only methods whose access"
                f" level is '{level}' are accepted. Check the schema with describe_method first."
            ),
            annotations=_ANNOTATIONS[level],
        )


def _call_tool(
    level: Access, deferred: dict[str, CatalogEntry], catalog: dict[str, CatalogEntry]
) -> Any:
    def call(
        method: Annotated[str, Field(description="A method id from search_methods.")],
        arguments: Annotated[
            dict[str, Any] | None, Field(description="Arguments matching describe_method's schema.")
        ] = None,
        *,
        ctx: Context[GlobusContext],
    ) -> dict[str, Any]:
        entry = resolve(deferred, catalog, method)
        if entry.spec.access != level:
            raise ToolError(
                f"{entry.id} has access '{entry.spec.access}'; use call_{entry.spec.access}_method."
            )
        try:
            params = entry.input_model.model_validate(arguments or {})
        except ValidationError as e:
            raise ToolError(_format_validation_error(entry, e)) from e
        return invoke(ctx, entry, params)

    call.__name__ = f"call_{level}_method"
    return call
