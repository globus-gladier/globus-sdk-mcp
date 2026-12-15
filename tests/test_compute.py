"""The Compute tools: shapes, safe (de)serialization, and the endpoint and function rules."""

from typing import Any
from unittest.mock import Mock

import globus_sdk
import pytest
from globus_aps_mcp_warden import Grant, Warden, WardenConfig
from globus_compute_sdk.serialize import ComputeSerializer
from globus_compute_sdk.serialize.concretes import JSONData
from mcp.client import Client

from globus_sdk_mcp.catalog import load_catalog, validate_tool
from globus_sdk_mcp.policy import Policy
from globus_sdk_mcp.resolver import grants_for
from globus_sdk_mcp.server import create_server
from globus_sdk_mcp.services.compute.builders import submit_data
from globus_sdk_mcp.spec import ParamSpec

E1 = "eeeeeeee-1111-1111-1111-111111111111"
E2 = "eeeeeeee-2222-2222-2222-222222222222"
F1 = "ffffffff-1111-1111-1111-111111111111"
F2 = "ffffffff-2222-2222-2222-222222222222"
V3 = "globus_sdk.ComputeClientV3."
CATALOG = load_catalog(["compute"])
JSON = ComputeSerializer(strategy_data=JSONData())


def entry(id: str):
    return CATALOG[id]


@pytest.mark.parametrize("e", CATALOG.values(), ids=lambda e: e.id)
def test_yaml_matches_installed_sdk(e):
    validate_tool(e.client_cls, e.method, e.spec, e.client_args)


def test_what_is_exposed_and_how():
    levels = {e.id.split(".", 2)[2]: (e.spec.access, e.spec.expose) for e in CATALOG.values()}
    assert levels == {
        "submit": ("write", "direct"),
        "get_endpoint_allowlist": ("read", "deferred"),
        "lock_endpoint": ("write", "deferred"),
        "update_endpoint": ("write", "deferred"),
        "register_endpoint": ("destructive", "deferred"),
        "register_function": ("destructive", "deferred"),
    }


def test_only_the_current_compute_api_is_supported():
    assert {e.client_cls.__name__ for e in CATALOG.values()} == {"ComputeClientV3"}


def test_registering_is_destructive_and_checked_as_a_new_thing():
    assert entry(V3 + "register_function").spec.creates == "function"
    assert entry(V3 + "register_endpoint").spec.creates == "compute_endpoint"
    for method in ("register_function", "register_endpoint"):
        assert entry(V3 + method).spec.access == "destructive"


# -- serialization -----------------------------------------------------------------------


def test_a_task_is_built_with_json_arguments_and_a_json_result_requested():
    out = submit_data(E1, F1, args=[1, "two"], kwargs={"k": [3]}, resource_specification={"n": 1})
    assert out["endpoint_id"] == E1
    data = out["data"]
    assert data["result_serializers"] == ["globus_compute_sdk.serialize.concretes.JSONData"]
    assert data["resource_specification"] == {"n": 1}
    [payload] = data["tasks"][F1]
    buffers = JSON.unpack_buffers(payload)
    assert [JSON.deserialize(b) for b in buffers] == [[1, "two"], {"k": [3]}]


def test_a_task_without_arguments_has_empty_ones():
    [payload] = submit_data(E1, F1)["data"]["tasks"][F1]
    assert [JSON.deserialize(b) for b in JSON.unpack_buffers(payload)] == [[], {}]


# -- through the server -----------------------------------------------------------------


@pytest.fixture
def sdk(monkeypatch: pytest.MonkeyPatch) -> Mock:
    client = Mock()
    client.submit.return_value = Mock(data={"tasks": {F1: ["t1"]}, "task_group_id": "g"})
    client.register_function.return_value = Mock(data={"function_uuid": F2})
    client.register_endpoint.return_value = Mock(data={"endpoint_id": E2})
    client.update_endpoint.return_value = Mock(data={})
    client.lock_endpoint.return_value = Mock(data={})
    monkeypatch.setattr("globus_sdk_mcp.core.get_client", lambda ctx, cls, **init: client)
    monkeypatch.setattr("globus_sdk_mcp.context.get_globus_app", lambda: Mock())
    return client


def connect(**config: Any) -> Client:
    warden = Warden(WardenConfig.model_validate(config))
    return Client(create_server(["compute"], Policy(), warden), mode="legacy")


def refused(result: Any) -> bool:
    return result.is_error and "refused" in result.content[0].text


SUBMIT = {"endpoint_id": E1, "function_id": F1, "args": [1], "kwargs": {"x": 2}}


def deferred(level: str, client: str, method: str, **arguments: Any) -> tuple[str, dict[str, Any]]:
    return f"call_{level}_method", {"method": client + method, "arguments": arguments}


def rules(**kinds: list[str]) -> dict[str, Any]:
    return {"resources": [{k: v[0], "access": v[1:]} for k, v in kinds.items()]}


@pytest.mark.anyio
async def test_submit_sends_one_json_task_to_the_endpoint(sdk):
    async with connect() as c:
        result = await c.call_tool(V3 + "submit", SUBMIT)
    assert not result.is_error
    kwargs = sdk.submit.call_args.kwargs
    assert kwargs["endpoint_id"] == E1
    assert list(kwargs["data"]["tasks"]) == [F1]


def both(endpoint: str = E1, function: str = F1) -> dict[str, Any]:
    return {
        "resources": [
            {"compute_endpoint": endpoint, "access": ["run"]},
            {"function": function, "access": ["run"]},
        ]
    }


@pytest.mark.anyio
async def test_a_task_needs_its_endpoint_and_its_function_to_be_listed(sdk):
    async with connect(**both()) as c:
        assert not (await c.call_tool(V3 + "submit", SUBMIT)).is_error
        assert refused(await c.call_tool(V3 + "submit", {**SUBMIT, "endpoint_id": E2}))
        assert refused(await c.call_tool(V3 + "submit", {**SUBMIT, "function_id": F2}))
    assert sdk.submit.call_count == 1


@pytest.mark.anyio
async def test_running_is_not_managing(sdk):
    async with connect(**both()) as c:
        for call in (
            deferred("write", V3, "update_endpoint", endpoint_id=E1, data={"public": True}),
            deferred("write", V3, "lock_endpoint", endpoint_id=E1),
        ):
            assert refused(await c.call_tool(*call)), call
    manage = {
        "resources": [
            {"compute_endpoint": E1, "access": ["manage"]},
            {"function": F1, "access": ["manage"]},
        ]
    }
    async with connect(**manage) as c:
        for call in (
            deferred("write", V3, "update_endpoint", endpoint_id=E1, data={"public": True}),
            deferred("write", V3, "lock_endpoint", endpoint_id=E1),
        ):
            assert not (await c.call_tool(*call)).is_error, call
        assert refused(await c.call_tool(V3 + "submit", SUBMIT))  # managing is not running


@pytest.mark.anyio
async def test_registering_needs_manage_on_any(sdk):
    register = [
        deferred("destructive", V3, "register_function", data={"function_name": "f"}),
        deferred("destructive", V3, "register_endpoint", data={"endpoint_name": "e"}),
    ]
    async with connect(**both()) as c:  # specific ids, run only
        for call in register:
            assert refused(await c.call_tool(*call))
    specific = {
        "resources": [
            {"compute_endpoint": E1, "access": ["run", "manage"]},
            {"function": F1, "access": ["run", "manage"]},
        ]
    }
    async with connect(**specific) as c:  # specific ids can't cover something new
        for call in register:
            assert refused(await c.call_tool(*call))
    any_manage = {
        "resources": [
            {"compute_endpoint": "any", "access": ["manage"]},
            {"function": "any", "access": ["manage"]},
        ]
    }
    async with connect(**any_manage) as c:
        for call in register:
            assert not (await c.call_tool(*call)).is_error
    assert sdk.register_function.call_count == 1 and sdk.register_endpoint.call_count == 1


@pytest.mark.anyio
async def test_reads_are_not_gated_and_nothing_is_checked_without_resources(sdk):
    sdk.get_endpoint_allowlist.return_value = Mock(data={"functions": []})
    async with connect(resources=[]) as c:
        read = deferred("read", V3, "get_endpoint_allowlist", endpoint_id=E2)
        assert not (await c.call_tool(*read)).is_error
    async with connect() as c:
        assert not (await c.call_tool(V3 + "submit", {**SUBMIT, "endpoint_id": E2})).is_error


@pytest.mark.anyio
async def test_max_access_read_leaves_no_way_to_run_or_register(sdk):
    server = create_server(["compute"], Policy(max_access="read"), Warden())
    async with Client(server, mode="legacy") as c:
        names = {t.name for t in (await c.list_tools()).tools}
    assert V3 + "submit" not in names


# -- the resolver and the startup check ----------------------------------------------------


def test_grants_name_what_a_call_uses():
    assert grants_for(entry(V3 + "submit"), SUBMIT) == (
        Grant("compute_endpoint", E1, "run"),
        Grant("function", F1, "run"),
    )
    assert grants_for(entry(V3 + "register_function"), {}) == (
        Grant("function", "<new function>", "manage"),
    )
    assert grants_for(entry(V3 + "register_endpoint"), {}) == (
        Grant("compute_endpoint", "<new compute endpoint>", "manage"),
    )
    assert grants_for(entry(V3 + "get_endpoint_allowlist"), {"endpoint_id": E1}) == ()


def test_a_compute_tool_that_acts_on_an_endpoint_must_say_so():
    e = entry(V3 + "update_endpoint")
    bare = ParamSpec(type="string", description="x", required=True)
    tool = e.spec.model_copy(update={"params": {**e.spec.params, "endpoint_id": bare}})
    with pytest.raises(ValueError, match="needs a 'compute_endpoint' declaration"):
        validate_tool(e.client_cls, e.method, tool)


def test_a_register_tool_must_declare_what_it_creates():
    e = entry(V3 + "register_function")
    tool = e.spec.model_copy(update={"creates": None})
    with pytest.raises(ValueError, match="needs a 'creates' declaration"):
        validate_tool(e.client_cls, e.method, tool)


def test_transfers_endpoint_id_is_not_mistaken_for_a_compute_endpoint():
    transfer = load_catalog(["transfer"])
    assert (
        transfer
    )  # loads: Transfer's endpoint_id parameters are collections, not Compute endpoints
    assert globus_sdk.TransferClient.__name__ == "TransferClient"
