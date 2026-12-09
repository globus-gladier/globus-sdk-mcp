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
    clients: dict[type[Any], Any] = field(default_factory=dict)


def get_client[C: BaseClient](ctx: Context[GlobusContext], client_cls: type[C]) -> C:
    """Return a cached, app-authenticated instance of any globus-sdk client class."""
    globus_ctx = ctx.request_context.lifespan_context
    if client_cls not in globus_ctx.clients:
        globus_ctx.clients[client_cls] = client_cls(app=globus_ctx.app)
    client: C = globus_ctx.clients[client_cls]
    return client


@asynccontextmanager
async def lifespan(server: MCPServer[GlobusContext]) -> AsyncIterator[GlobusContext]:
    yield GlobusContext(app=get_globus_app())
