"""Pydantic models describing the tools.yaml format."""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, model_validator

Access = Literal["read", "write", "destructive"]
ACCESS_LEVELS: tuple[Access, ...] = ("read", "write", "destructive")

# Parameter markers for ids the warden has access-level rules for.
GRANT_MARKS = ("index", "compute_endpoint", "function", "group", "gcs_endpoint")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ResourceSpec(_Strict):
    """Marks a string parameter as a path, so the warden can check it against path rules."""

    # The top-level string parameter holding the collection id this path is relative to.
    collection: str
    # Deleting counts as writing.
    access: Literal["read", "write"]
    # A top-level boolean parameter that, when true, lets the server expand wildcards in the path.
    # Such a path can't be checked, so the warden refuses it whenever path rules are in force.
    globs: str | None = None


class ParamSpec(_Strict):
    # `object` is a free-form JSON object (such as a flow's input), passed through as is.
    type: Literal["string", "integer", "number", "boolean", "array", "object"]
    # For `type: array`: either the fields of each object in the list (itself a mapping of
    # ParamSpecs), or `item_type` for a list of plain values.
    items: dict[str, "ParamSpec"] | None = None
    # `any` is a list of mixed JSON values (such as a function's positional arguments).
    item_type: Literal["string", "integer", "number", "boolean", "any"] | None = None
    description: str
    required: bool = False
    default: Any = None
    enum: list[str] | None = None
    minimum: int | float | None = None
    maximum: int | float | None = None
    min_length: int | None = None
    max_length: int | None = None
    # Hidden from the top-level tool arguments; the LLM can opt in via mcp_options.extended_params.
    extended: bool = False
    resource: ResourceSpec | None = None
    # Marks a top-level string parameter as the id of a flow this call runs or acts on, so the
    # warden can check it against flow rules. Flow input can't be path-checked, so this is how
    # a flow is allowed or refused.
    flow: bool = False
    # Marks a top-level string parameter as the id of a search index, and how the call uses it
    # (deleting entries counts as writing; changing the index or its roles is admin), so the
    # warden can check it against index rules.
    index: Literal["read", "write", "admin"] | None = None
    # Likewise for the id of a Compute endpoint or function, and how the call uses it: `run` (send
    # a task to the endpoint, or run the function) or `manage` (change, lock, delete).
    compute_endpoint: Literal["run", "manage"] | None = None
    function: Literal["run", "manage"] | None = None
    # A Globus group id: `read` (see it and its members), `members` (change its membership) or
    # `manage` (change or delete the group).
    group: Literal["read", "members", "manage"] | None = None
    # The hostname of a Globus Connect Server install the call talks to (and sends a token to).
    gcs_endpoint: Literal["read", "manage"] | None = None

    @property
    def is_id(self) -> bool:
        return bool(self.flow or any(getattr(self, kind) for kind in GRANT_MARKS))

    @model_validator(mode="after")
    def _check_items(self) -> "ParamSpec":
        if (self.type == "array") != ((self.items is not None) != (self.item_type is not None)):
            raise ValueError(
                "type: array needs exactly one of 'items' or 'item_type', and nothing else"
                " may have either"
            )
        if self.items and any(item.extended for item in self.items.values()):
            raise ValueError("fields inside 'items' cannot be extended")
        if self.items and any(item.is_id for item in self.items.values()):
            raise ValueError("ids of flows, indices, endpoints etc. must be top-level parameters")
        if self.is_id and self.type != "string":
            raise ValueError("only string parameters can be ids of flows, indices, endpoints, etc.")
        return self


class ResponseSpec(_Strict):
    # The key holding the list of items in a paginated response (Transfer uses "DATA").
    items: str = "DATA"
    # Keys kept from the top level of a paginated response (e.g. limit, offset, has_next_page).
    envelope: list[str] = []
    # Keys kept from each item in the list (paginated) or from the whole response (otherwise).
    # Empty means pass everything through.
    fields: list[str] = []
    # Extra item keys the LLM may opt into via the `mcp_options` tool argument.
    extended_fields: list[str] = []


class ToolSpec(_Strict):
    description: str
    # Required, so a forgotten tag fails loading instead of defaulting to something unsafe.
    #   read:        no side effects
    #   write:       creates or modifies things
    #   destructive: deletes or overwrites things
    access: Access
    # direct: registered as its own MCP tool. deferred: reachable only through the meta-tools.
    expose: Literal["direct", "deferred"] = "deferred"
    params: dict[str, ParamSpec] = {}
    # For tools that create something the warden has rules for: there is no id to check yet, so the
    # call is checked as managing a new one, which only an `any` rule with that access permits.
    creates: Literal["index", "compute_endpoint", "function", "group"] | None = None
    # Optional "module:function" escape hatch for methods that take rich SDK objects
    # (e.g. TransferData). It receives the validated tool params and returns SDK kwargs.
    builder: str | None = None
    response: ResponseSpec = ResponseSpec()
    # Optional "module:function" run on the SDK's response data before it is shaped, for results
    # that need decoding (Compute task results).
    postprocess: str | None = None
    # The SDK method to call, when the tool's name (which is its id) differs: several tools can
    # wrap one method, each with its own parameters and checks (a transfer timer and a flow timer
    # are both `create_timer`).
    sdk_method: str | None = None
    # The tool's payload is free-form and can't be checked against the warden's path rules, so a
    # warden with a `resources` section refuses it. Without one it runs as normal.
    unchecked: bool = False

    @property
    def summary(self) -> str:
        """First sentence of the description, for the method list."""
        text = " ".join(self.description.split())
        return text.split(". ")[0].rstrip(".") + "."


class ServiceSpec(_Strict):
    client: str  # name of a class exported by globus_sdk, e.g. TransferClient
    # For clients built around one resource (SpecificFlowClient takes a flow id): maps each
    # constructor argument to the tool parameter that supplies it. Those parameters are used to
    # build the client and are not passed to the SDK method.
    client_args: dict[str, str] = {}
    # Keyed by SDK method name. The MCP tool name is derived: globus_sdk.<client>.<method>.
    tools: dict[str, ToolSpec]
