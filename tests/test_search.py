"""The search tools: shapes, and the warden's index rules."""

from typing import Any
from unittest.mock import Mock

import globus_sdk
import pytest
from globus_aps_mcp_warden import Grant, Warden, WardenConfig
from mcp.client import Client
from pydantic import ValidationError

from globus_sdk_mcp.catalog import entry_id, load_catalog, validate_tool
from globus_sdk_mcp.core import shape_response
from globus_sdk_mcp.policy import Policy
from globus_sdk_mcp.resolver import grants_for
from globus_sdk_mcp.server import create_server
from globus_sdk_mcp.spec import ParamSpec

I1 = "11111111-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
I2 = "22222222-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
S = "globus_sdk.SearchClient."
CATALOG = load_catalog(["search"])


def entry(method: str):
    return CATALOG[entry_id(globus_sdk.SearchClient, method)]


@pytest.mark.parametrize("e", CATALOG.values(), ids=lambda e: e.id)
def test_yaml_matches_installed_sdk(e):
    validate_tool(e.client_cls, e.method, e.spec, e.client_args)


def test_what_is_exposed_and_how():
    levels = {e.method: (e.spec.access, e.spec.expose) for e in CATALOG.values()}
    assert {m for m, (a, x) in levels.items() if x == "direct"} == {
        "index_list",
        "get_index",
        "search",
        "post_search",
    }
    assert {m for m, (a, _) in levels.items() if a == "destructive"} == {
        "delete_entry",
        "delete_subject",
        "batch_delete_by_subject",
        "delete_by_query",
        "delete_index",
    }
    admin = {"create_index", "update_index", "reopen_index", "create_role", "delete_role"}
    assert admin <= {m for m, (a, _) in levels.items() if a == "write"}
    assert levels["delete_index"] == ("destructive", "deferred")


ADMIN = {"update_index", "reopen_index", "delete_index", "create_role", "delete_role"}


def test_every_tool_declares_how_it_uses_its_index():
    for e in CATALOG.values():
        marks = {p.index for p in e.spec.params.values() if p.index}
        if e.spec.access == "read":
            assert marks <= {"read"}, e.id
        elif e.method == "create_index":
            assert not marks and e.spec.creates == "index"
        elif e.method in ADMIN:
            assert marks == {"admin"}, e.id
        else:
            assert marks == {"write"}, e.id


def test_search_results_are_trimmed_under_gmeta():
    e = entry("search")
    shaped = shape_response(
        {
            "gmeta": [{"subject": "s", "entries": [{"content": {}}], "matched_principal_sets": []}],
            "total": 1,
            "count": 1,
            "offset": 0,
            "has_next_page": False,
            "index_id": "x",
        },
        e.spec.response,
    )
    assert shaped == {
        "total": 1,
        "count": 1,
        "offset": 0,
        "has_next_page": False,
        "data": [{"subject": "s", "entries": [{"content": {}}]}],
    }


def test_a_list_of_plain_values_is_a_list_of_strings():
    model = entry("batch_delete_by_subject").input_model
    assert model(index_id=I1, subjects=["a", "b"]).subjects == ["a", "b"]
    for bad in (["a", 1], "a", [{"subject": "a"}]):
        with pytest.raises(ValidationError):
            model(index_id=I1, subjects=bad)
    with pytest.raises(ValidationError):
        model(index_id=I1, subjects=["x"] * 1001)


@pytest.mark.anyio
async def test_changing_an_index_needs_admin_access_not_just_write(sdk):
    sdk.update_index.return_value = Mock(data={"id": I1})
    sdk.delete_index.return_value = Mock(data={"acknowledged": True})
    sdk.create_role.return_value = Mock(data={"id": "r"})
    sdk.delete_role.return_value = Mock(data={"success": True})
    role = {"role_name": "writer", "principal": "urn:globus:auth:identity:x"}
    calls = [
        deferred("write", "update_index", index_id=I1, display_name="n"),
        deferred("write", "create_role", index_id=I1, data=role),
        deferred("write", "delete_role", index_id=I1, role_id="r"),
        deferred("destructive", "delete_index", index_id=I1),
    ]
    async with connect(**rules((I1, ["read", "write"]))) as c:
        for call in calls:
            assert refused(await c.call_tool(*call))
    async with connect(**rules((I1, ["admin"]))) as c:
        for call in calls:
            assert not (await c.call_tool(*call)).is_error
    assert sdk.delete_index.call_count == 1


@pytest.mark.anyio
async def test_creating_an_index_needs_admin_on_any_index(sdk):
    sdk.create_index.return_value = Mock(data={"id": I2, "display_name": "n"})
    create = deferred("write", "create_index", display_name="n", description="d")
    for config in (rules((I1, ["admin"])), rules(("any", ["read", "write"])), {"resources": []}):
        async with connect(**config) as c:
            assert refused(await c.call_tool(*create)), config
    assert sdk.create_index.call_count == 0
    async with connect(**rules(("any", ["admin"]))) as c:
        assert not (await c.call_tool(*create)).is_error
    async with connect() as c:  # no rules: nothing is checked
        assert not (await c.call_tool(*create)).is_error


def test_a_create_index_tool_must_say_so():
    e = entry("create_index")
    tool = e.spec.model_copy(update={"creates": None})
    with pytest.raises(ValueError, match="needs a .creates. declaration"):
        validate_tool(e.client_cls, e.method, tool)


def test_array_params_need_exactly_one_kind_of_item():
    for kwargs in ({}, {"items": {}, "item_type": "string"}, {"item_type": "string"}):
        if kwargs == {"item_type": "string"}:
            ParamSpec(type="array", description="x", **kwargs)  # fine
            continue
        with pytest.raises(ValidationError):
            ParamSpec(type="array", description="x", **kwargs)
    with pytest.raises(ValidationError):
        ParamSpec(type="string", description="x", item_type="string")


# -- through the server -----------------------------------------------------------------


@pytest.fixture
def sdk(monkeypatch: pytest.MonkeyPatch) -> Mock:
    client = Mock()
    client.search.return_value = Mock(data={"gmeta": [], "total": 0})
    client.post_search.return_value = Mock(data={"gmeta": [], "total": 0})
    client.ingest.return_value = Mock(data={"task_id": "t1"})
    client.delete_subject.return_value = Mock(data={"acknowledged": True})
    client.delete_by_query.return_value = Mock(data={"task_id": "t2"})
    client.batch_delete_by_subject.return_value = Mock(data={"task_id": "t3"})
    client.get_task.return_value = Mock(data={"state": "SUCCESS"})
    client.index_list.return_value = Mock(data={"index_list": []})
    monkeypatch.setattr("globus_sdk_mcp.core.get_client", lambda ctx, cls, **init: client)
    monkeypatch.setattr("globus_sdk_mcp.context.get_globus_app", lambda: Mock())
    return client


def connect(**config: Any) -> Client:
    warden = Warden(WardenConfig.model_validate(config))
    return Client(create_server(["search"], Policy(), warden), mode="legacy")


def refused(result: Any) -> bool:
    return result.is_error and "refused" in result.content[0].text


def deferred(level: str, method: str, **arguments: Any) -> tuple[str, dict[str, Any]]:
    return f"call_{level}_method", {"method": S + method, "arguments": arguments}


def rules(*pairs: tuple[str, list[str]]) -> dict[str, Any]:
    return {"resources": [{"index": i, "access": a} for i, a in pairs]}


@pytest.mark.anyio
async def test_search_passes_the_index_through_to_the_sdk(sdk):
    async with connect() as c:
        result = await c.call_tool(S + "search", {"index_id": I1, "q": "x", "limit": 5})
    assert not result.is_error
    sdk.search.assert_called_once_with(index_id=I1, q="x", limit=5)


@pytest.mark.anyio
async def test_reading_needs_read_access_to_that_index(sdk):
    async with connect(**rules((I1, ["read"]))) as c:
        assert not (await c.call_tool(S + "search", {"index_id": I1, "q": "x"})).is_error
        assert refused(await c.call_tool(S + "search", {"index_id": I2, "q": "x"}))
        assert refused(await c.call_tool(S + "post_search", {"index_id": I2, "data": {"q": "*"}}))
    assert sdk.search.call_count == 1 and sdk.post_search.call_count == 0


@pytest.mark.anyio
async def test_writing_does_not_imply_reading(sdk):
    async with connect(**rules((I1, ["write"]))) as c:
        assert refused(await c.call_tool(S + "search", {"index_id": I1, "q": "x"}))
        ingest = deferred("write", "ingest", index_id=I1, data={"ingest_type": "GMetaEntry"})
        assert not (await c.call_tool(*ingest)).is_error


@pytest.mark.anyio
async def test_ingest_needs_write_access(sdk):
    ingest = deferred("write", "ingest", index_id=I1, data={"ingest_type": "GMetaEntry"})
    async with connect(**rules((I1, ["read"]))) as c:
        assert refused(await c.call_tool(*ingest))
    assert sdk.ingest.call_count == 0


@pytest.mark.anyio
async def test_deleting_counts_as_writing(sdk):
    calls = [
        deferred("destructive", "delete_subject", index_id=I1, subject="s"),
        deferred("destructive", "delete_by_query", index_id=I1, data={"q": "*"}),
        deferred("destructive", "batch_delete_by_subject", index_id=I1, subjects=["a"]),
    ]
    async with connect(**rules((I1, ["read"]))) as c:
        for call in calls:
            assert refused(await c.call_tool(*call))
    async with connect(**rules((I1, ["write"]))) as c:
        for call in calls:
            assert not (await c.call_tool(*call)).is_error
    assert sdk.delete_by_query.call_count == 1


@pytest.mark.anyio
async def test_any_index_at_read_level_still_refuses_writes(sdk):
    async with connect(**rules(("any", ["read"]))) as c:
        assert not (await c.call_tool(S + "search", {"index_id": I2, "q": "x"})).is_error
        ingest = deferred("write", "ingest", index_id=I2, data={})
        assert refused(await c.call_tool(*ingest))


@pytest.mark.anyio
async def test_listing_indices_and_task_status_are_not_gated(sdk):
    async with connect(resources=[]) as c:
        assert not (await c.call_tool(S + "index_list", {})).is_error
        assert not (await c.call_tool(*deferred("read", "get_task", task_id="t1"))).is_error


@pytest.mark.anyio
async def test_without_resources_nothing_is_checked(sdk):
    async with connect() as c:
        assert not (await c.call_tool(S + "search", {"index_id": I2, "q": "x"})).is_error


# -- the resolver and the startup check -------------------------------------------------


def test_indices_come_from_the_marked_parameters_with_their_access():
    assert grants_for(entry("search"), {"index_id": I1, "q": "x"}) == (Grant("index", I1, "read"),)
    assert grants_for(entry("delete_subject"), {"index_id": I1, "subject": "s"}) == (
        Grant("index", I1, "write"),
    )
    assert grants_for(entry("index_list"), {}) == ()
    assert grants_for(entry("delete_index"), {"index_id": I1}) == (Grant("index", I1, "admin"),)
    assert grants_for(entry("create_index"), {"display_name": "n"}) == (
        Grant("index", "<new index>", "admin"),
    )
    assert grants_for(entry("search"), {"index_id": 5}) == (Grant("index", "", "read"),)


def test_an_index_parameter_without_a_declaration_fails_at_startup():
    e = entry("search")
    bare = ParamSpec(type="string", description="x", required=True)
    tool = e.spec.model_copy(update={"params": {**e.spec.params, "index_id": bare}})
    with pytest.raises(ValueError, match="needs an 'index' declaration"):
        validate_tool(e.client_cls, e.method, tool)


def test_an_index_parameter_cannot_be_optional():
    e = entry("search")
    optional = e.spec.params["index_id"].model_copy(update={"required": False})
    tool = e.spec.model_copy(update={"params": {**e.spec.params, "index_id": optional}})
    with pytest.raises(ValueError, match="required and not extended"):
        validate_tool(e.client_cls, e.method, tool)
