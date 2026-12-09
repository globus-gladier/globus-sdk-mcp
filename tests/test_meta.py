from dataclasses import replace
from unittest.mock import Mock

import globus_sdk
import pytest
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from globus_sdk_mcp.catalog import load_catalog
from globus_sdk_mcp.context import GlobusContext
from globus_sdk_mcp.server import create_server

PREFIX = "globus_sdk.TransferClient."


@pytest.fixture
def mcp() -> MCPServer:
    return create_server(["transfer"])


@pytest.fixture
def client() -> Mock:
    return Mock()


async def call(mcp: MCPServer, client: Mock, name: str, args: dict):
    ctx = Mock()
    ctx.request_context.lifespan_context = GlobusContext(
        app=Mock(), clients={globus_sdk.TransferClient: client}
    )
    tool = mcp._tool_manager.get_tool(name)
    return await tool.run(args, context=ctx, convert_result=False)


def response(data: dict) -> Mock:
    return Mock(data=data)


@pytest.mark.anyio
async def test_meta_tools_registered_for_each_access_level_present(mcp):
    names = {t.name for t in await mcp.list_tools()}
    assert {
        "search_methods",
        "describe_method",
        "call_read_method",
        "call_write_method",
        "call_destructive_method",
    } <= names
    # deferred methods are not listed individually
    assert PREFIX + "submit_delete" not in names and PREFIX + "get_endpoint" not in names


@pytest.mark.anyio
async def test_no_meta_tools_without_deferred_entries():
    catalog = {
        k: replace(e, spec=e.spec.model_copy(update={"expose": "direct"}))
        for k, e in load_catalog(["transfer"]).items()
    }
    from globus_sdk_mcp.meta import register_meta

    mcp = MCPServer("t")
    register_meta(mcp, catalog)
    assert await mcp.list_tools() == []


@pytest.mark.anyio
async def test_annotations_per_call_tool(mcp):
    ann = {t.name: t.annotations for t in await mcp.list_tools()}
    assert ann["call_read_method"].read_only_hint is True
    assert ann["call_write_method"].destructive_hint is False
    assert ann["call_destructive_method"].destructive_hint is True


@pytest.mark.anyio
async def test_search_ranks_by_name_and_filters_by_access(mcp, client):
    out = await call(mcp, client, "search_methods", {"query": "cancel task"})
    assert out["results"][0]["method"] == PREFIX + "cancel_task"
    out = await call(mcp, client, "search_methods", {"query": "delete", "access": "read"})
    assert out["results"] == []
    out = await call(mcp, client, "search_methods", {})
    assert out["total_matches"] == 4  # only deferred methods are searchable


@pytest.mark.anyio
async def test_describe_returns_schema_and_call_tool(mcp, client):
    out = await call(mcp, client, "describe_method", {"method": PREFIX + "submit_delete"})
    assert out["call_with"] == "call_destructive_method"
    assert set(out["arguments_schema"]["properties"]) == {
        "endpoint_id",
        "path",
        "label",
        "mcp_options",
    }


@pytest.mark.anyio
async def test_call_read_method_projects_response(mcp, client):
    client.get_endpoint.return_value = response({"id": "e", "display_name": "n", "secret": "x"})
    out = await call(
        mcp,
        client,
        "call_read_method",
        {"method": PREFIX + "get_endpoint", "arguments": {"endpoint_id": "e"}},
    )
    client.get_endpoint.assert_called_once_with(endpoint_id="e")
    assert out == {"id": "e", "display_name": "n"}


@pytest.mark.anyio
async def test_destructive_call_builds_delete_data_with_extended_params(mcp, client):
    client.submit_delete.return_value = response({"task_id": "t", "code": "Accepted"})
    out = await call(
        mcp,
        client,
        "call_destructive_method",
        {
            "method": PREFIX + "submit_delete",
            "arguments": {
                "endpoint_id": "e",
                "path": "/old",
                "mcp_options": {"extended_params": {"recursive": True}},
            },
        },
    )
    data = client.submit_delete.call_args.kwargs["data"]
    assert isinstance(data, globus_sdk.DeleteData)
    assert data["DATA"][0]["path"] == "/old" and data["recursive"] is True
    assert out == {"task_id": "t", "code": "Accepted"}


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("tool", "method", "right"),
    [
        ("call_read_method", "submit_delete", "call_destructive_method"),
        ("call_read_method", "cancel_task", "call_write_method"),
        ("call_write_method", "get_endpoint", "call_read_method"),
        ("call_write_method", "submit_delete", "call_destructive_method"),
        ("call_destructive_method", "cancel_task", "call_write_method"),
    ],
)
async def test_wrong_access_level_is_refused_without_calling_sdk(mcp, client, tool, method, right):
    with pytest.raises(ToolError, match=right):
        await call(mcp, client, tool, {"method": PREFIX + method, "arguments": {}})
    assert client.method_calls == []


@pytest.mark.anyio
async def test_unknown_method_suggests_close_matches(mcp, client):
    with pytest.raises(ToolError, match="cancel_task"):
        await call(mcp, client, "call_write_method", {"method": PREFIX + "cancel_tsk"})


@pytest.mark.anyio
async def test_direct_method_cannot_be_called_through_meta_tools(mcp, client):
    with pytest.raises(ToolError, match="own tool"):
        await call(mcp, client, "call_read_method", {"method": PREFIX + "get_task"})


@pytest.mark.anyio
async def test_extended_param_at_top_level_gets_a_helpful_error(mcp, client):
    with pytest.raises(ToolError, match=r"mcp_options\.extended_params\.recursive"):
        await call(
            mcp,
            client,
            "call_destructive_method",
            {
                "method": PREFIX + "submit_delete",
                "arguments": {"endpoint_id": "e", "path": "/x", "recursive": True},
            },
        )
    assert client.method_calls == []


@pytest.mark.anyio
async def test_missing_required_argument_error_includes_schema(mcp, client):
    with pytest.raises(ToolError, match="Expected schema"):
        await call(
            mcp, client, "call_write_method", {"method": PREFIX + "cancel_task", "arguments": {}}
        )
    assert client.method_calls == []


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("remove files", "submit_delete"),
        ("create a folder", "operation_mkdir"),
        ("stop a transfer", "cancel_task"),
        ("collection details", "get_endpoint"),
    ],
)
async def test_search_finds_methods_by_synonym(mcp, client, query, expected):
    out = await call(mcp, client, "search_methods", {"query": query})
    assert out["results"][0]["method"] == PREFIX + expected
