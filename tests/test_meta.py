import json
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
        "list_methods",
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
async def test_list_methods_lists_only_deferred_methods_one_line_each(mcp, client):
    out = await call(mcp, client, "list_methods", {})
    assert out["count"] == len(out["methods"]) > 4
    assert (
        f"{PREFIX}cancel_task [write]: Cancel a Globus Transfer task that has not yet completed."
        in out["methods"]
    )
    assert not any("get_task" in m for m in out["methods"])  # direct tools are not listed


@pytest.mark.anyio
async def test_list_methods_filters_by_access_and_client(mcp, client):
    reads = await call(mcp, client, "list_methods", {"access": "read"})
    names = [m.split(" ")[0] for m in reads["methods"]]
    assert PREFIX + "get_endpoint" in names and PREFIX + "cancel_task" not in names
    assert all("[read]" in m for m in reads["methods"])
    some = await call(mcp, client, "list_methods", {"client": "TransferClient", "access": "read"})
    assert some["count"] == reads["count"]
    with pytest.raises(ToolError, match="Available: TransferClient"):
        await call(mcp, client, "list_methods", {"client": "NopeClient"})


@pytest.mark.anyio
async def test_unrestricted_list_has_no_restriction_note(mcp, client):
    assert "note" not in await call(mcp, client, "list_methods", {})


@pytest.mark.anyio
async def test_describe_returns_schema_and_call_tool(mcp, client):
    result = await call(mcp, client, "describe_method", {"method": PREFIX + "submit_delete"})
    out = result.structured_content
    assert json.loads(result.content[0].text) == out
    assert "\n" not in result.content[0].text  # compact, not indented
    assert '"title"' not in result.content[0].text  # generated titles only repeat the names
    assert out["call_with"] == "call_destructive_method"
    assert set(out["arguments_schema"]["properties"]) == {
        "endpoint",
        "DATA",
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
                "endpoint": "e",
                "DATA": [{"path": "/old"}, {"path": "/older"}],
                "mcp_options": {"extended_params": {"recursive": True}},
            },
        },
    )
    data = client.submit_delete.call_args.kwargs["data"]
    assert isinstance(data, globus_sdk.DeleteData)
    assert [i["path"] for i in data["DATA"]] == ["/old", "/older"]
    assert data["recursive"] is True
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
                "arguments": {"endpoint": "e", "DATA": [{"path": "/x"}], "recursive": True},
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
async def test_restricted_server_lists_only_permitted_methods_and_says_why():
    from globus_sdk_mcp.policy import Policy

    mcp = create_server(["transfer"], Policy(max_access="read"))
    out = await call(mcp, Mock(), "list_methods", {})
    assert all("[read]" in m for m in out["methods"])
    assert (
        f"{PREFIX}get_endpoint [read]: Get the details of a single Globus Transfer endpoint"
        " or collection."
    ) in out["methods"]
    assert not any("cancel_task" in m for m in out["methods"])
    assert "only permits methods up to 'read'" in out["note"]


def test_restricted_server_tells_the_model_up_front():
    from globus_sdk_mcp.policy import Policy

    restricted = create_server(["transfer"], Policy(max_access="read"))
    assert "only permits methods up to 'read'" in restricted.instructions
    assert "only permits" not in create_server(["transfer"]).instructions
