"""Run a catalog entry against the SDK. Knows nothing about how the tool was exposed to MCP."""

from http import HTTPStatus
from typing import Any

import globus_sdk
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel

from globus_sdk_mcp.catalog import MCP_OPTIONS, CatalogEntry
from globus_sdk_mcp.context import GlobusContext, get_client
from globus_sdk_mcp.spec import ResponseSpec


def _plain(value: Any) -> Any:
    """Nested objects (such as array items) as plain dicts, with unset fields dropped."""
    if isinstance(value, BaseModel):
        return value.model_dump(exclude_none=True)
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value


def call_arguments(entry: CatalogEntry, params: BaseModel) -> tuple[dict[str, Any], list[str]]:
    """The arguments a call will really use (basic params, extended defaults, and any extended
    params the model passed), plus the extra response fields it asked for."""
    kwargs = {name: _plain(getattr(params, name)) for name in entry.basic_params}
    # Extended params are hidden from the schema, but their defaults (e.g. a default sort order)
    # still apply to every call.
    kwargs.update(
        {n: p.default for n, p in entry.spec.params.items() if p.extended and p.default is not None}
    )
    options = getattr(params, MCP_OPTIONS, None)
    extended_params: BaseModel | None = getattr(options, "extended_params", None)
    if extended_params:
        kwargs.update(extended_params.model_dump(exclude_none=True))
    extra_fields: list[str] = getattr(options, "include_fields", [])
    return kwargs, extra_fields


def invoke(ctx: Context[GlobusContext], entry: CatalogEntry, params: BaseModel) -> dict[str, Any]:
    """Call the SDK method for `entry` with already-validated `params` (an entry.input_model)."""
    kwargs, extra_fields = call_arguments(entry, params)
    client = get_client(
        ctx, entry.client_cls, **{arg: kwargs.pop(p) for arg, p in entry.client_args.items()}
    )

    if entry.builder:
        sdk_kwargs = entry.builder(**kwargs)
    else:
        sdk_kwargs = {k: v for k, v in kwargs.items() if v is not None}

    try:
        res = _call_with_consent(getattr(client, entry.sdk_method), client, sdk_kwargs)
    except globus_sdk.GlobusAPIError as e:
        message = f"{entry.id} failed: {e}"
        if e.http_status == HTTPStatus.UNAUTHORIZED:
            message += (
                "\nAuthentication failed (401). The server's Globus credentials are probably"
                " missing, wrong, or for a different Globus environment; this is a server"
                " configuration problem, not something to retry."
            )
        raise ToolError(message) from e
    data = entry.postprocess(res.data) if entry.postprocess else res.data
    return shape_response(data, entry.spec.response, extra_fields)


def _call_with_consent(method: Any, client: Any, kwargs: dict[str, Any]) -> Any:
    """Call an SDK method; on ConsentRequired, request the missing scopes and retry once."""
    try:
        return method(**kwargs)
    except globus_sdk.GlobusAPIError as e:
        if e.http_status == HTTPStatus.FORBIDDEN and e.code == "ConsentRequired":
            for scope in e.info.consent_required.required_scopes:
                client.add_app_scope(scope)
            return method(**kwargs)
        raise


def _project(obj: dict[str, Any], fields: list[str]) -> dict[str, Any]:
    return {k: obj[k] for k in fields if k in obj} if fields else obj


def shape_response(
    data: dict[str, Any] | list[Any], spec: ResponseSpec, extra_fields: list[str] | None = None
) -> dict[str, Any]:
    fields = [*spec.fields, *(extra_fields or [])] if spec.fields else []
    if isinstance(data, list):  # some services answer with a bare list
        return {"data": [_project(item, fields) for item in data]}
    if spec.items in data:
        out = {k: data[k] for k in spec.envelope if k in data}
        out["data"] = [_project(item, fields) for item in data[spec.items]]
        return out
    return _project(data, fields)
