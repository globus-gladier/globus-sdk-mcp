"""The catalog: every tool described in services/*/*.yaml, validated against the SDK.

The catalog knows nothing about MCP. Adapters (see adapters.py) decide how entries are exposed.
"""

import importlib
import inspect
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Literal, cast

import globus_sdk
import yaml
from pydantic import BaseModel, ConfigDict, Field, create_model

from globus_sdk_mcp.spec import GRANT_MARKS, ParamSpec, ServiceSpec, ToolSpec

SERVICES_DIR = Path(__file__).parent / "services"

# Reserved tool argument, handled by this server and never forwarded to the SDK.
MCP_OPTIONS = "mcp_options"

# Unknown keys are errors, not silently dropped (an LLM may put an extended param at top level).
_STRICT = ConfigDict(extra="forbid")

_PY_TYPES: dict[str, Any] = {
    "string": str,
    "integer": int,
    "number": float,
    "boolean": bool,
    "object": dict[str, Any],
    "any": Any,
}


@dataclass(frozen=True)
class CatalogEntry:
    id: str  # canonical identifier, e.g. "globus_sdk.TransferClient.task_list"
    service: str
    method: str  # the tool's name; `sdk_method` is what is called
    client_cls: type[globus_sdk.BaseClient]
    spec: ToolSpec
    # name -> (annotation, default); default is `...` when required. Required fields come first.
    # This one structure drives both the input model and direct tools' function signatures.
    fields: dict[str, tuple[Any, Any]]
    input_model: type[BaseModel]
    builder: Callable[..., dict[str, Any]] | None
    # Client constructor argument -> the tool parameter that supplies it (see ServiceSpec).
    client_args: dict[str, str]
    postprocess: Callable[[Any], Any] | None = None

    @property
    def sdk_method(self) -> str:
        return self.spec.sdk_method or self.method

    @property
    def basic_params(self) -> list[str]:
        return [n for n in self.fields if n != MCP_OPTIONS]


def unknown_argument_hint(entry: CatalogEntry, name: str) -> str | None:
    """If `name` is a hidden extended parameter passed at the top level, say where it belongs."""
    param = entry.spec.params.get(name)
    if param and param.extended:
        return f"{name!r} is an extended parameter; pass it as {MCP_OPTIONS}.extended_params.{name}"
    return None


def entry_id(client_cls: type[globus_sdk.BaseClient], method: str) -> str:
    return f"globus_sdk.{client_cls.__name__}.{method}"


def available_services() -> list[str]:
    return sorted(d.name for d in SERVICES_DIR.iterdir() if _spec_files(d))


def _spec_files(service_dir: Path) -> list[Path]:
    """A service's tool files. One file per SDK client class, since each names its client."""
    return sorted(service_dir.glob("*.yaml"))


def load_catalog(services: Iterable[str] | None = None) -> dict[str, CatalogEntry]:
    catalog: dict[str, CatalogEntry] = {}
    for service in services if services is not None else available_services():
        for file in _spec_files(SERVICES_DIR / service):
            spec = ServiceSpec.model_validate(yaml.safe_load(file.read_text()))
            client_cls = _client_class(spec)
            for method, tool in spec.tools.items():
                entry = _build_entry(service, client_cls, method, tool, spec.client_args)
                if entry.id in catalog:
                    raise ValueError(f"duplicate tool {entry.id}")
                catalog[entry.id] = entry
    return catalog


def _client_class(spec: ServiceSpec) -> type[globus_sdk.BaseClient]:
    cls = getattr(globus_sdk, spec.client, None)
    if not (isinstance(cls, type) and issubclass(cls, globus_sdk.BaseClient)):
        raise ValueError(f"{spec.client!r} is not a globus-sdk client class")
    return cls


_PATH_NAME = re.compile(r"(^|_)paths?$")


def _check_resources(name: str, tool: ToolSpec) -> None:
    """Every path parameter must say what it is relative to and how it is used. Otherwise a new
    tool's paths would silently escape the warden's path rules."""

    def check(param: str, p: ParamSpec) -> None:
        if p.type == "string" and _PATH_NAME.search(param) and p.resource is None:
            raise ValueError(f"{name}: path parameter {param!r} needs a 'resource' declaration")
        if p.resource is None:
            return
        if p.type != "string":
            raise ValueError(f"{name}: {param!r}: only string parameters can be resources")
        for ref, kind in ((p.resource.collection, "string"), (p.resource.globs, "boolean")):
            if ref is not None and getattr(tool.params.get(ref), "type", None) != kind:
                raise ValueError(f"{name}: {param!r}: {ref!r} must be a top-level {kind} parameter")

    for param, p in tool.params.items():
        check(param, p)
        for item, ip in (p.items or {}).items():
            check(item, ip)


_INDEX_NAME = re.compile(r"(^|_)index_?ids?$")
_CREATES = re.compile(r"(create|register)_\w*?(index|endpoint|function|group)$")
_GROUP_NAME = re.compile(r"(^|_)group_?ids?$")


def _check_grants(name: str, method: str, client_cls: type, tool: ToolSpec) -> None:
    """Every parameter holding the id of a search index, or of a Compute endpoint or function that
    a tool acts on, must say how the call uses it. Otherwise it would silently escape the warden's
    rules for that kind."""
    if tool.creates and tool.access == "read":
        raise ValueError(f"{name}: a tool that creates something can't be read access")
    managed = "Compute" in client_cls.__name__ or "Groups" in client_cls.__name__
    if _CREATES.fullmatch(method) and not tool.creates and managed:
        raise ValueError(f"{name}: creating something needs a 'creates' declaration")
    if re.fullmatch(r"create_\w*index", method) and not tool.creates:
        raise ValueError(f"{name}: creating an index needs a 'creates' declaration")
    compute = "Compute" in client_cls.__name__
    for param, p in tool.params.items():
        marks = [k for k in GRANT_MARKS if getattr(p, k)]
        if len(marks) > 1:
            raise ValueError(f"{name}: {param!r} can't be more than one kind of id")
        if marks and (p.extended or not p.required):
            raise ValueError(f"{name}: id {param!r} must be required and not extended")
        if p.type != "string" or marks:
            continue
        if _INDEX_NAME.search(param):
            raise ValueError(f"{name}: index id parameter {param!r} needs an 'index' declaration")
        if "GCS" in client_cls.__name__ and param == "gcs_address":
            raise ValueError(f"{name}: 'gcs_address' needs a 'gcs_endpoint' declaration")
        if "Groups" in client_cls.__name__ and _GROUP_NAME.search(param):
            raise ValueError(f"{name}: group id parameter {param!r} needs a 'group' declaration")
        if compute and tool.access != "read" and param in ("endpoint_id", "function_id"):
            kind = "compute_endpoint" if param == "endpoint_id" else "function"
            raise ValueError(f"{name}: {param!r} needs a '{kind}' declaration")


_FLOW_NAME = re.compile(r"(^|_)flow_?ids?$")


def _check_flows(name: str, client_cls: type, tool: ToolSpec, client_args: dict[str, str]) -> None:
    """A tool that starts or acts on a flow must say which parameter holds the flow id. Otherwise
    it would silently skip the warden's flow rules, and a flow's input can't be path-checked."""
    for param, p in tool.params.items():
        if p.flow and (p.extended or not p.required):
            raise ValueError(f"{name}: flow id {param!r} must be required and not extended")
        if tool.access == "read" or p.flow:
            continue
        flow_client = "Flow" in client_cls.__name__ and param in client_args.values()
        if p.type == "string" and (_FLOW_NAME.search(param) or flow_client):
            raise ValueError(f"{name}: flow id parameter {param!r} needs 'flow: true'")


def validate_tool(
    client_cls: type[globus_sdk.BaseClient],
    method: str,
    tool: ToolSpec,
    client_args: dict[str, str] | None = None,
) -> None:
    """Fail fast if the YAML has drifted from the installed SDK."""
    name = entry_id(client_cls, method)
    sdk_method = getattr(client_cls, tool.sdk_method or method, None)
    if sdk_method is None:
        raise ValueError(f"{name}: no such method")
    for param, p in tool.params.items():
        if param == MCP_OPTIONS:
            raise ValueError(f"{name}: {MCP_OPTIONS!r} is a reserved parameter name")
        if p.extended and p.required:
            raise ValueError(f"{name}: required parameter {param!r} cannot be extended")
    client_args = client_args or {}
    for arg, param in client_args.items():
        arg_spec = tool.params.get(param)
        if arg_spec is None or not arg_spec.required or arg_spec.extended:
            raise ValueError(f"{name}: client argument {arg!r} needs a required {param!r}")
        if arg_spec.type != "string":
            raise ValueError(f"{name}: client argument {arg!r}: {param!r} must be a string")
    _check_resources(name, tool)
    _check_flows(name, client_cls, tool, client_args)
    _check_grants(name, method, client_cls, tool)
    if tool.builder:
        return  # the builder owns the SDK call shape
    sdk_params = inspect.signature(sdk_method).parameters
    for param in tool.params:
        if param not in sdk_params and param not in client_args.values():
            raise ValueError(f"{name}: SDK method has no parameter {param!r}")


def _item_model(name: str, p: ParamSpec) -> type[BaseModel]:
    """The model for one object of an `array` parameter, built from its `items` fields."""
    assert p.items is not None
    fields = {
        k: (_annotation(item, k), ... if item.required else item.default)
        for k, item in sorted(p.items.items(), key=lambda kv: not kv[1].required)
    }
    return create_model(f"{name}_item", __config__=_STRICT, **fields)  # type: ignore[call-overload,no-any-return]


def _annotation(p: ParamSpec, name: str) -> Any:
    base: Any
    if p.type == "array" and p.item_type:
        base = cast(Any, list)[_PY_TYPES[p.item_type]]
    elif p.type == "array":
        base = list[_item_model(name, p)]  # type: ignore[misc]
    else:
        base = Literal[tuple(p.enum)] if p.enum else _PY_TYPES[p.type]
    constraints: dict[str, Any] = {"description": p.description}
    if p.minimum is not None:
        constraints["ge"] = p.minimum
    if p.maximum is not None:
        constraints["le"] = p.maximum
    if p.min_length is not None:
        constraints["min_length"] = p.min_length
    if p.max_length is not None:
        constraints["max_length"] = p.max_length
    if not p.required and p.default is None:
        base = base | None
    return Annotated[base, Field(**constraints)]


def strip_titles(schema: Any) -> Any:
    """A JSON schema without the `title` annotations pydantic adds (they only repeat the name)."""
    if isinstance(schema, dict):
        return {
            k: strip_titles(v)
            for k, v in schema.items()
            if not (k == "title" and isinstance(v, str))
        }
    if isinstance(schema, list):
        return [strip_titles(v) for v in schema]
    return schema


def input_schema(entry: CatalogEntry) -> dict[str, Any]:
    return strip_titles(entry.input_model.model_json_schema())  # type: ignore[no-any-return]


def _options_description(tool: ToolSpec) -> str:
    """Short on purpose: the options' names and types are already in the typed schema."""
    parts = []
    if tool.response.extended_fields:
        parts.append("include_fields: extra result fields")
    if any(p.extended for p in tool.params.values()):
        parts.append("extended_params: extra arguments")
    return "Optional. " + "; ".join(parts) + "."


def _options_model(id: str, tool: ToolSpec) -> type[BaseModel] | None:
    """A typed `mcp_options` object, so the schema shows the LLM exactly what it can ask for."""
    fields: dict[str, Any] = {}
    if tool.response.extended_fields:
        fields["include_fields"] = (
            list[Literal[tuple(tool.response.extended_fields)]],  # type: ignore[misc]
            Field(
                default_factory=list,
                description=(
                    "Extra fields to include for each result, in addition to the basic ones."
                    " Only request what you need."
                ),
            ),
        )
    extended = {k: p for k, p in tool.params.items() if p.extended}
    if extended:
        param_fields: dict[str, Any] = {
            k: (_annotation(p, k), p.default) for k, p in extended.items()
        }
        fields["extended_params"] = (
            create_model(f"{id}.extended_params", __config__=_STRICT, **param_fields) | None,
            Field(default=None, description="Additional optional arguments for this method."),
        )
    return create_model(f"{id}.{MCP_OPTIONS}", __config__=_STRICT, **fields) if fields else None


def _build_entry(
    service: str,
    client_cls: type[globus_sdk.BaseClient],
    method: str,
    tool: ToolSpec,
    client_args: dict[str, str],
) -> CatalogEntry:
    validate_tool(client_cls, method, tool, client_args)
    id = entry_id(client_cls, method)

    basic = sorted(
        ((k, p) for k, p in tool.params.items() if not p.extended),
        key=lambda kv: not kv[1].required,
    )
    fields: dict[str, tuple[Any, Any]] = {
        k: (_annotation(p, k), ... if p.required else p.default) for k, p in basic
    }
    options = _options_model(id, tool)
    if options is not None:
        fields[MCP_OPTIONS] = (
            Annotated[options | None, Field(description=_options_description(tool))],
            None,
        )

    builder = None
    if tool.builder:
        module_name, _, func_name = tool.builder.partition(":")
        builder = getattr(importlib.import_module(module_name), func_name)

    postprocess = None
    if tool.postprocess:
        module_name, _, func_name = tool.postprocess.partition(":")
        postprocess = getattr(importlib.import_module(module_name), func_name)

    return CatalogEntry(
        id=id,
        service=service,
        method=method,
        client_cls=client_cls,
        spec=tool,
        fields=fields,
        input_model=create_model(id, __config__=_STRICT, **fields),  # type: ignore[call-overload]
        builder=builder,
        client_args=client_args,
        postprocess=postprocess,
    )
