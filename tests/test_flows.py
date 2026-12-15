"""The flows tools: shapes, per-flow clients, and the warden's flow rules."""

from typing import Any
from unittest.mock import Mock

import globus_sdk
import pytest
from globus_aps_mcp_warden import Warden, WardenConfig
from mcp.client import Client

from globus_sdk_mcp.catalog import entry_id, load_catalog, validate_tool
from globus_sdk_mcp.context import GlobusContext, get_client
from globus_sdk_mcp.core import shape_response
from globus_sdk_mcp.policy import Policy
from globus_sdk_mcp.resolver import flows_for
from globus_sdk_mcp.server import create_server
from globus_sdk_mcp.spec import ParamSpec

F1 = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
F2 = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
FLOWS = "globus_sdk.FlowsClient."
RUN = "globus_sdk.SpecificFlowClient."
CATALOG = load_catalog(["flows"])


def entry(client: type[globus_sdk.BaseClient], method: str):
    return CATALOG[entry_id(client, method)]


# -- the catalog ------------------------------------------------------------------------


@pytest.mark.parametrize("e", CATALOG.values(), ids=lambda e: e.id)
def test_yaml_matches_installed_sdk(e):
    validate_tool(e.client_cls, e.method, e.spec, e.client_args)


def test_what_is_exposed_and_how():
    levels = {e.method: (e.spec.access, e.spec.expose) for e in CATALOG.values()}
    assert levels == {
        "list_flows": ("read", "deferred"),
        "get_flow": ("read", "deferred"),
        "list_runs": ("read", "deferred"),
        "get_run": ("read", "deferred"),
        "get_run_logs": ("read", "deferred"),
        "cancel_run": ("write", "deferred"),
        "run_flow": ("write", "direct"),
        "validate_run": ("read", "deferred"),
        "resume_run": ("write", "deferred"),
    }


def test_run_flow_takes_a_free_form_body_and_hides_the_flow_id_from_the_sdk():
    run = entry(globus_sdk.SpecificFlowClient, "run_flow")
    schema = run.input_model.model_json_schema()
    assert schema["properties"]["body"]["type"] == "object"
    assert set(schema["required"]) == {"flow_id", "body"}
    assert run.client_args == {"flow_id": "flow_id"}
    # Not offered: they would let a model hand a run to other people.
    assert not {"run_managers", "run_monitors"} & set(run.fields)


@pytest.mark.parametrize(
    ("method", "key", "fields"),
    [("list_flows", "flows", ["id", "title"]), ("get_run_logs", "entries", ["time", "code"])],
)
def test_paginated_responses_are_trimmed_under_their_own_key(method, key, fields):
    e = entry(globus_sdk.FlowsClient, method)
    item = {**dict.fromkeys(fields, "x"), "details": {"big": True}}
    shaped = shape_response(
        {key: [item], "has_next_page": True, "marker": "m", "limit": 10, "other": 1},
        e.spec.response,
    )
    assert shaped == {
        "has_next_page": True,
        "marker": "m",
        "limit": 10,
        "data": [dict.fromkeys(fields, "x")],
    }


# -- one client per flow ----------------------------------------------------------------


class Fake:
    def __init__(self, flow_id: str, app: Any) -> None:
        self.flow_id = flow_id


def test_a_client_is_built_and_cached_per_flow():
    ctx = Mock()
    ctx.request_context.lifespan_context = GlobusContext(app=Mock())
    a = get_client(ctx, Fake, flow_id=F1)
    assert get_client(ctx, Fake, flow_id=F1) is a
    assert get_client(ctx, Fake, flow_id=F2) is not a
    assert a.flow_id == F1


# -- running through the server ---------------------------------------------------------


@pytest.fixture
def sdk(monkeypatch: pytest.MonkeyPatch) -> Mock:
    client = Mock()
    client.run_flow.return_value = Mock(data={"run_id": "r1", "status": "ACTIVE", "extra": 1})
    client.resume_run.return_value = Mock(data={"run_id": "r1", "status": "ACTIVE"})
    client.validate_run.return_value = Mock(data={"ok": True})
    client.get_flow.return_value = Mock(data={"id": F1, "title": "T", "input_schema": {}})
    client.init = []

    def fake(ctx: Any, cls: Any, **init: Any) -> Mock:
        client.init.append((cls, init))
        return client

    monkeypatch.setattr("globus_sdk_mcp.core.get_client", fake)
    monkeypatch.setattr("globus_sdk_mcp.context.get_globus_app", lambda: Mock())
    return client


def connect(**config: Any) -> Client:
    warden = Warden(WardenConfig.model_validate(config))
    return Client(create_server(["flows"], Policy(), warden), mode="legacy")


def refused(result: Any) -> bool:
    return result.is_error and "refused" in result.content[0].text


def run_args(flow: str = F1, **body: Any) -> dict[str, Any]:
    return {"flow_id": flow, "body": body or {"x": 1}, "label": "L"}


def deferred(level: str, method: str, **arguments: Any) -> tuple[str, dict[str, Any]]:
    return f"call_{level}_method", {"method": RUN + method, "arguments": arguments}


@pytest.mark.anyio
async def test_run_flow_builds_the_client_from_the_flow_id_and_sends_the_rest(sdk):
    async with connect() as c:
        result = await c.call_tool(RUN + "run_flow", run_args())
    assert not result.is_error
    assert sdk.init == [(globus_sdk.SpecificFlowClient, {"flow_id": F1})]
    sdk.run_flow.assert_called_once_with(body={"x": 1}, label="L")
    assert "extra" not in result.content[0].text  # response is trimmed


@pytest.mark.anyio
async def test_nothing_is_checked_without_resources(sdk):
    async with connect(max_access="write") as c:
        assert not (await c.call_tool(RUN + "run_flow", run_args(F2))).is_error


@pytest.mark.anyio
async def test_only_listed_flows_run(sdk):
    async with connect(resources=[{"flow": F1}]) as c:
        assert not (await c.call_tool(RUN + "run_flow", run_args(F1))).is_error
        assert refused(await c.call_tool(RUN + "run_flow", run_args(F2)))
    assert sdk.run_flow.call_count == 1


@pytest.mark.anyio
async def test_a_flows_input_is_not_path_checked_so_the_flow_is_what_is_allowed(sdk):
    body = {"source": {"id": "c9", "path": "/anywhere"}}
    async with connect(resources=[{"flow": F1}]) as c:
        assert not (await c.call_tool(RUN + "run_flow", run_args(F1, **body))).is_error


@pytest.mark.anyio
async def test_any_runs_every_flow(sdk):
    async with connect(resources=[{"flow": "any"}]) as c:
        assert not (await c.call_tool(RUN + "run_flow", run_args(F2))).is_error


@pytest.mark.anyio
async def test_resuming_a_run_needs_its_flow_to_be_allowed_too(sdk):
    async with connect(resources=[{"flow": F1}]) as c:
        ok = await c.call_tool(*deferred("write", "resume_run", flow_id=F1, run_id="r1"))
        bad = await c.call_tool(*deferred("write", "resume_run", flow_id=F2, run_id="r1"))
    assert not ok.is_error and refused(bad)
    assert sdk.resume_run.call_count == 1


@pytest.mark.anyio
async def test_validating_runs_nothing_so_it_is_not_gated(sdk):
    async with connect(resources=[{"flow": F1}]) as c:
        result = await c.call_tool(*deferred("read", "validate_run", flow_id=F2, body={"x": 1}))
    assert not result.is_error


@pytest.mark.anyio
async def test_reading_flows_and_runs_is_not_gated(sdk):
    async with connect(resources=[]) as c:
        assert not (
            await c.call_tool(
                "call_read_method", {"method": FLOWS + "get_flow", "arguments": {"flow_id": F2}}
            )
        ).is_error


@pytest.mark.anyio
async def test_max_access_read_leaves_no_way_to_run_a_flow(sdk):
    server = create_server(["flows"], Policy(max_access="read"), Warden())
    async with Client(server, mode="legacy") as c:
        names = {t.name for t in (await c.list_tools()).tools}
    assert RUN + "run_flow" not in names
    assert FLOWS + "get_flow" not in names  # reads are deferred, not hidden


# -- the resolver and the startup check -------------------------------------------------


def test_flows_come_from_the_marked_parameter_only():
    run = entry(globus_sdk.SpecificFlowClient, "run_flow")
    assert flows_for(run, {"flow_id": F1, "body": {"flow_id": F2}}) == (F1,)
    assert flows_for(run, {"flow_id": 7}) == ("",)  # unreadable: nothing lists it
    assert flows_for(entry(globus_sdk.FlowsClient, "get_run"), {"run_id": "r"}) == ()


def test_a_tool_that_acts_on_a_flow_must_say_which_parameter_is_the_flow():
    e = entry(globus_sdk.SpecificFlowClient, "run_flow")
    bare = ParamSpec(type="string", description="x", required=True)
    tool = e.spec.model_copy(update={"params": {**e.spec.params, "flow_id": bare}})
    with pytest.raises(ValueError, match="needs 'flow: true'"):
        validate_tool(e.client_cls, e.method, tool, e.client_args)


def test_a_client_argument_needs_a_required_string_parameter():
    e = entry(globus_sdk.SpecificFlowClient, "run_flow")
    for bad in ({"flow_id": "missing"}, {"flow_id": "label"}):
        with pytest.raises(ValueError, match="client argument"):
            validate_tool(e.client_cls, e.method, e.spec, bad)


def test_a_flow_id_cannot_be_optional_or_hidden():
    e = entry(globus_sdk.SpecificFlowClient, "run_flow")
    optional = e.spec.params["flow_id"].model_copy(update={"required": False})
    tool = e.spec.model_copy(update={"params": {**e.spec.params, "flow_id": optional}})
    with pytest.raises(ValueError, match="required and not extended"):
        validate_tool(e.client_cls, e.method, tool)


@pytest.mark.anyio
async def test_paths_and_flows_are_checked_together(sdk):
    sdk.operation_ls.return_value = Mock(data={"path": "/", "DATA": []})
    rules = [{"collection": "c1", "read": ["/data/"]}, {"flow": F1}]
    warden = Warden(WardenConfig.model_validate({"resources": rules}))
    async with Client(create_server(["transfer", "flows"], Policy(), warden), mode="legacy") as c:
        ls = "globus_sdk.TransferClient.operation_ls"
        assert not (await c.call_tool(ls, {"endpoint_id": "c1", "path": "/data/"})).is_error
        assert refused(await c.call_tool(ls, {"endpoint_id": "c1", "path": "/other/"}))
        assert not (await c.call_tool(RUN + "run_flow", run_args(F1))).is_error
        assert refused(await c.call_tool(RUN + "run_flow", run_args(F2)))
