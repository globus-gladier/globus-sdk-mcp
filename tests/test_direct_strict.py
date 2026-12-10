from unittest.mock import Mock

import globus_sdk
import pytest
from mcp.server.mcpserver.exceptions import ToolError

from globus_sdk_mcp.context import GlobusContext
from globus_sdk_mcp.server import create_server

LS = "globus_sdk.TransferClient.operation_ls"


async def run(args: dict, client: Mock):
    mcp = create_server(["transfer"])
    ctx = Mock()
    ctx.request_context.lifespan_context = GlobusContext(
        app=Mock(), clients={globus_sdk.TransferClient: client}
    )
    return await mcp._tool_manager.get_tool(LS).run(args, context=ctx, convert_result=False)


@pytest.mark.anyio
async def test_extended_param_at_top_level_is_an_error_with_a_hint():
    client = Mock()
    with pytest.raises(ToolError, match=r"mcp_options\.extended_params\.show_hidden"):
        await run({"endpoint_id": "e", "path": "/", "show_hidden": False}, client)
    assert client.method_calls == []  # nothing was silently dropped and then executed


@pytest.mark.anyio
async def test_unknown_argument_is_rejected():
    client = Mock()
    with pytest.raises(ToolError, match="Extra inputs are not permitted"):
        await run({"endpoint_id": "e", "path": "/", "bogus": 1}, client)
    assert client.method_calls == []


@pytest.mark.anyio
async def test_valid_direct_call_still_works():
    client = Mock()
    client.operation_ls.return_value = Mock(data={"path": "/", "DATA": []})
    out = await run(
        {
            "endpoint_id": "e",
            "path": "/",
            "mcp_options": {"extended_params": {"show_hidden": False}},
        },
        client,
    )
    assert out == {"path": "/", "data": []}
    assert client.operation_ls.call_args.kwargs["show_hidden"] is False


@pytest.mark.anyio
async def test_schema_advertises_no_additional_properties():
    tools = {t.name: t for t in await create_server(["transfer"]).list_tools()}
    assert all(
        t.input_schema["additionalProperties"] is False for t in tools.values() if "." in t.name
    )
