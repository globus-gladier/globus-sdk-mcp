from unittest.mock import Mock

import globus_sdk
import pytest
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from globus_sdk_mcp.adapters import register_direct
from globus_sdk_mcp.catalog import entry_id, load_catalog, validate_tool
from globus_sdk_mcp.context import GlobusContext
from globus_sdk_mcp.core import invoke, shape_response

CATALOG = load_catalog(["transfer"])


def entry(method: str):
    return CATALOG[entry_id(globus_sdk.TransferClient, method)]


TOOLS = {e.method: e.spec for e in CATALOG.values()}


def make_tool(method: str, client: Mock):
    ctx = Mock()
    ctx.request_context.lifespan_context = GlobusContext(
        app=Mock(), clients={globus_sdk.TransferClient: client}
    )
    e = entry(method)
    return lambda **kw: invoke(ctx, e, e.input_model(**kw))


def response(data: dict) -> Mock:
    return Mock(data=data)


@pytest.mark.parametrize("method", TOOLS)
def test_yaml_matches_installed_sdk(method):
    validate_tool(globus_sdk.TransferClient, method, TOOLS[method])


def test_tool_names_are_sdk_paths():
    assert set(CATALOG) == {f"globus_sdk.TransferClient.{m}" for m in TOOLS}
    assert entry("endpoint_search").id == "globus_sdk.TransferClient.endpoint_search"


def test_list_directory_maps_sdk_name_and_projects_fields():
    client = Mock()
    client.operation_ls.return_value = response(
        {"path": "/", "DATA": [{"name": "a", "type": "file", "size": 1, "extra": "x"}]}
    )
    out = make_tool("operation_ls", client)(endpoint_id="abc", path="/", limit=5, offset=0)
    client.operation_ls.assert_called_once_with(endpoint_id="abc", path="/", limit=5, offset=0)
    assert out == {"path": "/", "data": [{"name": "a", "type": "file", "size": 1}]}


def test_unset_optional_params_are_omitted():
    client = Mock()
    client.task_list.return_value = response({"limit": 10, "offset": 0, "DATA": []})
    make_tool("task_list", client)(limit=10, offset=0, filter=None)
    client.task_list.assert_called_once_with(limit=10, offset=0, orderby="request_time DESC")


def test_submit_uses_builder_to_make_transfer_data():
    client = Mock()
    client.submit_transfer.return_value = response({"task_id": "t1", "code": "Accepted"})
    out = make_tool("submit_transfer", client)(
        source_endpoint="s",
        destination_endpoint="d",
        DATA=[{"source_path": "/a", "destination_path": "/b"}],
        label="x",
    )
    (data,) = client.submit_transfer.call_args.kwargs.values()
    assert isinstance(data, globus_sdk.TransferData)
    assert data["source_endpoint"] == "s" and data["DATA"][0]["destination_path"] == "/b"
    assert out == {"task_id": "t1", "code": "Accepted"}


def test_api_error_becomes_tool_error():
    client = Mock()

    class FakeAPIError(globus_sdk.GlobusAPIError):
        def __init__(self):
            Exception.__init__(self, "404 Not Found")
            self.http_status, self.code = 404, "EndpointNotFound"

    client.get_task.side_effect = FakeAPIError()
    with pytest.raises(ToolError, match=r"globus_sdk\.TransferClient\.get_task failed"):
        make_tool("get_task", client)(task_id="nope")


def test_unknown_sdk_param_is_rejected():
    bad = TOOLS["get_task"].model_copy(
        update={"params": {"bogus": TOOLS["get_task"].params["task_id"]}}
    )
    with pytest.raises(ValueError, match="bogus"):
        validate_tool(globus_sdk.TransferClient, "get_task", bad)


def test_shape_response_passthrough_without_fields():
    assert shape_response(
        {"a": 1}, TOOLS["get_task"].response.model_copy(update={"fields": []})
    ) == {"a": 1}


TASK = {"task_id": "t", "status": "ACTIVE", "faults": 2, "owner_id": "u", "secret": "x"}


def test_basic_fields_by_default():
    client = Mock()
    client.task_list.return_value = response({"limit": 10, "offset": 0, "DATA": [TASK]})
    out = make_tool("task_list", client)(limit=10, offset=0)
    assert out["data"] == [{"task_id": "t", "status": "ACTIVE", "faults": 2}]


def test_mcp_options_adds_extended_fields_and_is_not_forwarded_to_sdk():
    client = Mock()
    client.task_list.return_value = response({"limit": 10, "offset": 0, "DATA": [TASK]})
    fn = make_tool("task_list", client)
    options = build_options("task_list", include_fields=["owner_id"])
    out = fn(limit=10, offset=0, mcp_options=options)
    assert out["data"] == [{"task_id": "t", "status": "ACTIVE", "faults": 2, "owner_id": "u"}]
    client.task_list.assert_called_once_with(limit=10, offset=0, orderby="request_time DESC")


def build_options(method: str, **kw):
    return entry(method).input_model.model_fields["mcp_options"].annotation.__args__[0](**kw)


def test_unknown_extended_field_is_rejected_by_schema():
    with pytest.raises(ValueError):
        build_options("task_list", include_fields=["not_a_field"])


def test_reserved_param_name_rejected():
    tool = TOOLS["get_task"].model_copy(
        update={"params": {"mcp_options": TOOLS["get_task"].params["task_id"]}}
    )
    with pytest.raises(ValueError, match="reserved"):
        validate_tool(globus_sdk.TransferClient, "get_task", tool)


async def _schema(method: str) -> dict:
    mcp = MCPServer("t")
    register_direct(mcp, CATALOG)
    tools = {t.name: t for t in await mcp.list_tools()}
    return tools[entry(method).id].input_schema


@pytest.mark.anyio
async def test_extended_params_are_hidden_from_top_level_schema():
    props = (await _schema("operation_ls"))["properties"]
    assert set(props) == {"endpoint_id", "path", "limit", "offset", "mcp_options"}
    ext = (await _schema("operation_ls"))["$defs"]["extended_params"]
    assert set(ext["properties"]) == {"show_hidden", "orderby", "filter", "local_user"}


@pytest.mark.anyio
async def test_tool_without_extended_options_has_no_mcp_options():
    assert "mcp_options" in (await _schema("task_event_list"))["properties"]  # has extended_fields
    assert set((await _schema("get_task"))["properties"]) == {"task_id", "mcp_options"}


def test_extended_params_are_forwarded_to_sdk():
    client = Mock()
    client.operation_ls.return_value = response({"path": "/", "DATA": []})
    options = build_options(
        "operation_ls", extended_params={"show_hidden": True, "orderby": "name"}
    )
    make_tool("operation_ls", client)(
        endpoint_id="e", path="/", limit=5, offset=0, mcp_options=options
    )
    client.operation_ls.assert_called_once_with(
        endpoint_id="e", path="/", limit=5, offset=0, show_hidden=True, orderby="name"
    )


def test_extended_params_reach_the_builder():
    client = Mock()
    client.submit_transfer.return_value = response({"task_id": "t1"})
    options = build_options(
        "submit_transfer", extended_params={"sync_level": 3, "verify_checksum": True}
    )
    make_tool("submit_transfer", client)(
        source_endpoint="s",
        destination_endpoint="d",
        DATA=[{"source_path": "/a", "destination_path": "/b", "recursive": True}],
        mcp_options=options,
    )
    data = client.submit_transfer.call_args.kwargs["data"]
    assert data["sync_level"] == 3 and data["verify_checksum"] is True
    assert data["DATA"][0]["recursive"] is True


def test_invalid_extended_param_rejected():
    with pytest.raises(ValueError):
        build_options("submit_transfer", extended_params={"sync_level": 9})


def test_required_param_cannot_be_extended():
    p = TOOLS["get_task"].params["task_id"].model_copy(update={"extended": True})
    tool = TOOLS["get_task"].model_copy(update={"params": {"task_id": p}})
    with pytest.raises(ValueError, match="cannot be extended"):
        validate_tool(globus_sdk.TransferClient, "get_task", tool)


def test_access_is_required():
    from pydantic import ValidationError

    from globus_sdk_mcp.spec import ToolSpec

    with pytest.raises(ValidationError, match="access"):
        ToolSpec.model_validate({"description": "x"})


@pytest.mark.anyio
async def test_direct_tool_annotations_derive_from_access():
    mcp = MCPServer("t")
    register_direct(mcp, CATALOG)
    by_name = {t.name: t.annotations for t in await mcp.list_tools()}
    assert by_name[entry("get_task").id].read_only_hint is True
    submit = by_name[entry("submit_transfer").id]
    assert submit.read_only_hint is False and submit.destructive_hint is False


@pytest.mark.anyio
async def test_deferred_tools_are_not_registered_directly():
    deferred = dict(CATALOG)
    target = entry("get_task")
    spec = target.spec.model_copy(update={"expose": "deferred"})
    from dataclasses import replace

    deferred[target.id] = replace(target, spec=spec)
    mcp = MCPServer("t")
    register_direct(mcp, deferred)
    names = {t.name for t in await mcp.list_tools()}
    assert target.id not in names and entry("task_list").id in names


def test_summary_is_first_sentence():
    assert TOOLS["get_task"].summary == "Get the status and details of a Globus Transfer task."
    assert TOOLS["endpoint_search"].summary.endswith("visible to the user.")


def test_extended_param_defaults_apply_without_mcp_options():
    client = Mock()
    client.task_list.return_value = response({"limit": 10, "offset": 0, "DATA": []})
    make_tool("task_list", client)(limit=10, offset=0)
    assert client.task_list.call_args.kwargs["orderby"] == "request_time DESC"


def test_explicit_extended_param_overrides_default():
    client = Mock()
    client.task_list.return_value = response({"limit": 10, "offset": 0, "DATA": []})
    options = build_options("task_list", extended_params={"orderby": "request_time ASC"})
    make_tool("task_list", client)(limit=10, offset=0, mcp_options=options)
    assert client.task_list.call_args.kwargs["orderby"] == "request_time ASC"


def test_401_error_explains_it_is_a_server_credentials_problem():
    client = Mock()

    class Unauthorized(globus_sdk.GlobusAPIError):
        def __init__(self):
            Exception.__init__(self, "401 Unauthorized: Basic auth failed")
            self.http_status, self.code = 401, "Unauthorized"

    client.get_task.side_effect = Unauthorized()
    with pytest.raises(ToolError, match="credentials"):
        make_tool("get_task", client)(task_id="t")


@pytest.mark.anyio
async def test_mcp_options_description_names_its_keys():
    schema = await _schema("task_list")
    desc = schema["properties"]["mcp_options"]["description"]
    assert "include_fields" in desc and "extended_params" in desc
    assert "orderby" in str(schema["$defs"])  # the typed schema names the options


def test_errors_only_filters_events_through_query_params():
    client = Mock()
    client.task_event_list.return_value = response({"limit": 10, "offset": 0, "DATA": []})
    options = build_options("task_event_list", extended_params={"errors_only": True})
    make_tool("task_event_list", client)(task_id="t", limit=10, offset=0, mcp_options=options)
    assert client.task_event_list.call_args.kwargs["query_params"] == {"filter": "is_error:1"}


def test_events_unfiltered_by_default():
    client = Mock()
    client.task_event_list.return_value = response({"limit": 10, "offset": 0, "DATA": []})
    make_tool("task_event_list", client)(task_id="t", limit=10, offset=0)
    assert "query_params" not in client.task_event_list.call_args.kwargs


def test_task_defaults_include_endpoint_names_and_retry_signs():
    # An ACTIVE task that keeps failing shows only in nice_status and faults.
    for name in ("get_task", "task_list"):
        fields = TOOLS[name].response.fields
        assert {"source_endpoint_display_name", "nice_status", "faults"} <= set(fields)
        assert "nice_status" not in TOOLS[name].response.extended_fields


def test_submit_builds_the_action_provider_document():
    client = Mock()
    client.submit_transfer.return_value = response({"task_id": "t1"})
    options = build_options(
        "submit_transfer",
        extended_params={
            "filter_rules": [
                {"method": "include", "type": "file", "name": "*.txt"},
                {"method": "exclude", "type": "file", "name": "*"},
            ],
            "store_base_path_info": True,
            "skip_source_errors": True,
            "deadline": "2030-01-01T00:00:00+00:00",
        },
    )
    make_tool("submit_transfer", client)(
        source_endpoint="s",
        destination_endpoint="d",
        DATA=[
            {"source_path": "/dir/", "destination_path": "/out/", "recursive": True},
            {"source_path": "/f", "destination_path": "/g", "external_checksum": "abc"},
        ],
        mcp_options=options,
    )
    doc = dict(client.submit_transfer.call_args.kwargs["data"])
    assert doc["DATA_TYPE"] == "transfer"
    assert (doc["source_endpoint"], doc["destination_endpoint"]) == ("s", "d")
    first, second = doc["DATA"]
    assert first["recursive"] is True and second["external_checksum"] == "abc"
    assert doc["filter_rules"][0] == {
        "DATA_TYPE": "filter_rule",
        "method": "include",
        "type": "file",
        "name": "*.txt",
    }
    assert doc["store_base_path_info"] is True and doc["skip_source_errors"] is True


def test_submit_schema_rejects_bad_input():
    model = entry("submit_transfer").input_model
    ok = {"source_endpoint": "s", "destination_endpoint": "d"}
    item = {"source_path": "/a", "destination_path": "/b"}
    model(**ok, DATA=[item])
    for bad in ([], [{"source_path": "/a"}], [{**item, "bogus": 1}]):
        with pytest.raises(ValueError):
            model(**ok, DATA=bad)  # empty, missing destination_path, unknown field
    with pytest.raises(ValueError):  # the old flat shape is gone
        model(**ok, source_path="/a", destination_path="/b")


def test_filter_rules_are_validated_and_limited():
    for bad in ([{"method": "maybe"}], [{"method": "exclude", "type": "link"}]):
        with pytest.raises(ValueError):
            build_options("submit_transfer", extended_params={"filter_rules": bad})
    too_many = [{"method": "exclude", "name": "x"}] * 21
    with pytest.raises(ValueError):
        build_options("submit_transfer", extended_params={"filter_rules": too_many})


def test_array_params_need_items_and_only_arrays_have_them():
    from pydantic import ValidationError

    from globus_sdk_mcp.spec import ParamSpec

    with pytest.raises(ValidationError, match="items"):
        ParamSpec(type="array", description="x")
    with pytest.raises(ValidationError, match="items"):
        ParamSpec(type="string", description="x", items={})


def test_delete_builds_the_action_provider_document():
    client = Mock()
    client.submit_delete.return_value = response({"task_id": "t1"})
    options = build_options(
        "submit_delete",
        extended_params={"recursive": True, "ignore_missing": True, "store_base_path_info": True},
    )
    make_tool("submit_delete", client)(
        endpoint="e", DATA=[{"path": "dir/"}, {"path": "file.txt"}], mcp_options=options
    )
    doc = dict(client.submit_delete.call_args.kwargs["data"])
    assert doc["DATA_TYPE"] == "delete" and doc["endpoint"] == "e"
    assert [i["path"] for i in doc["DATA"]] == ["dir/", "file.txt"]
    assert doc["recursive"] is True and doc["store_base_path_info"] is True


def test_delete_schema_rejects_the_old_flat_shape():
    model = entry("submit_delete").input_model
    model(endpoint="e", DATA=[{"path": "/x"}])
    for bad in ({"endpoint": "e", "DATA": []}, {"endpoint_id": "e", "DATA": [{"path": "/x"}]}):
        with pytest.raises(ValueError):
            model(**bad)
