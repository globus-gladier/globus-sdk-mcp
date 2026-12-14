"""Pydantic models describing the tools.yaml format."""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, model_validator

Access = Literal["read", "write", "destructive"]
ACCESS_LEVELS: tuple[Access, ...] = ("read", "write", "destructive")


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
    type: Literal["string", "integer", "number", "boolean", "array"]
    # For `type: array`: the fields of each object in the list (itself a mapping of ParamSpecs).
    items: dict[str, "ParamSpec"] | None = None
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

    @model_validator(mode="after")
    def _check_items(self) -> "ParamSpec":
        if (self.type == "array") != (self.items is not None):
            raise ValueError("'items' is required for, and only allowed on, type: array")
        if self.items and any(item.extended for item in self.items.values()):
            raise ValueError("fields inside 'items' cannot be extended")
        return self


class ResponseSpec(_Strict):
    # Keys kept from the top level of a paginated response (e.g. limit, offset, has_next_page).
    envelope: list[str] = []
    # Keys kept from each item in "DATA" (paginated) or from the whole response (otherwise).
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
    # Optional "module:function" escape hatch for methods that take rich SDK objects
    # (e.g. TransferData). It receives the validated tool params and returns SDK kwargs.
    builder: str | None = None
    response: ResponseSpec = ResponseSpec()

    @property
    def summary(self) -> str:
        """First sentence of the description, for the method list."""
        text = " ".join(self.description.split())
        return text.split(". ")[0].rstrip(".") + "."


class ServiceSpec(_Strict):
    client: str  # name of a class exported by globus_sdk, e.g. TransferClient
    # Keyed by SDK method name. The MCP tool name is derived: globus_sdk.<client>.<method>.
    tools: dict[str, ToolSpec]
