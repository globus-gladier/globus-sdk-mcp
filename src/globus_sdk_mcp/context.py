from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

from globus_sdk import BaseClient, GlobusApp
from mcp.server.mcpserver import Context, MCPServer

from globus_sdk_mcp.auth import get_globus_app


@dataclass
class GlobusContext:
    app: GlobusApp
    clients: dict[Any, Any] = field(default_factory=dict)


def get_client[C: BaseClient](ctx: Context[GlobusContext], client_cls: type[C], **init: Any) -> C:
    """Return a cached, app-authenticated instance of any globus-sdk client class. `init` is for
    clients tied to one resource (e.g. a SpecificFlowClient per flow id): one instance per value."""
    globus_ctx = ctx.request_context.lifespan_context
    key = (client_cls, tuple(sorted(init.items()))) if init else client_cls
    if key not in globus_ctx.clients:
        globus_ctx.clients[key] = client_cls(**init, app=globus_ctx.app)
    client: C = globus_ctx.clients[key]
    return client


@asynccontextmanager
async def lifespan(server: MCPServer[GlobusContext]) -> AsyncIterator[GlobusContext]:
    yield GlobusContext(app=get_globus_app())
