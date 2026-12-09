"""Pydantic models describing the tools.yaml format."""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

Access = Literal["read", "write", "destructive"]
ACCESS_LEVELS: tuple[Access, ...] = ("read", "write", "destructive")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ParamSpec(_Strict):
    type: Literal["string", "integer", "number", "boolean"]
    description: str
    required: bool = False
    default: Any = None
    enum: list[str] | None = None
    minimum: int | float | None = None
    maximum: int | float | None = None
    min_length: int | None = None
    # Hidden from the top-level tool arguments; the LLM can opt in via mcp_options.extended_params.
    extended: bool = False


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
    # Extra search terms for the meta-tool search (synonyms the SDK method name doesn't contain).
    keywords: list[str] = []
    params: dict[str, ParamSpec] = {}
    # Optional "module:function" escape hatch for methods that take rich SDK objects
    # (e.g. TransferData). It receives the validated tool params and returns SDK kwargs.
    builder: str | None = None
    response: ResponseSpec = ResponseSpec()

    @property
    def summary(self) -> str:
        """First sentence of the description, for search results."""
        text = " ".join(self.description.split())
        return text.split(". ")[0].rstrip(".") + "."


class ServiceSpec(_Strict):
    client: str  # name of a class exported by globus_sdk, e.g. TransferClient
    # Keyed by SDK method name. The MCP tool name is derived: globus_sdk.<client>.<method>.
    tools: dict[str, ToolSpec]
