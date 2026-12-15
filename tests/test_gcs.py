"""The Globus Connect Server tools, and the rule on which hosts a token may be sent to."""

from typing import Any
from unittest.mock import Mock

import globus_sdk
import pytest
from globus_aps_mcp_warden import Grant, Warden, WardenConfig
from mcp.client import Client

from globus_sdk_mcp.catalog import load_catalog, validate_tool
from globus_sdk_mcp.core import shape_response
from globus_sdk_mcp.policy import Policy
from globus_sdk_mcp.resolver import grants_for
from globus_sdk_mcp.server import create_server
from globus_sdk_mcp.spec import ParamSpec

HOST = "abc123.data.globus.org"
OTHER = "evil.example.com"
G = "globus_sdk.GCSClient."
CATALOG = load_catalog(["gcs"])


def entry(method: str):
    return CATALOG[G + method]


@pytest.mark.parametrize("e", CATALOG.values(), ids=lambda e: e.id)
def test_yaml_matches_installed_sdk(e):
    validate_tool(e.client_cls, e.method, e.spec, e.client_args)


def test_what_is_exposed_and_how():
    assert {e.method: (e.spec.access, e.spec.expose) for e in CATALOG.values()} == {
        "get_gcs_info": ("read", "deferred"),
        "get_endpoint": ("read", "deferred"),
        "get_collection_list": ("read", "deferred"),
        "get_collection": ("read", "direct"),
        "get_storage_gateway_list": ("read", "deferred"),
        "get_storage_gateway": ("read", "deferred"),
        "get_role_list": ("read", "deferred"),
        "get_role": ("read", "deferred"),
        "create_collection": ("write", "deferred"),
        "update_collection": ("write", "deferred"),
        "delete_collection": ("destructive", "deferred"),
        "create_role": ("write", "deferred"),
        "delete_role": ("write", "deferred"),
    }


def test_every_tool_names_the_host_it_sends_its_token_to():
    for e in CATALOG.values():
        marks = e.spec.params["gcs_address"].gcs_endpoint
        assert marks == ("read" if e.spec.access == "read" else "manage"), e.id
        assert e.client_args == {"gcs_address": "gcs_address"}


def test_storage_gateways_and_credentials_are_not_exposed():
    names = {e.method for e in CATALOG.values()}
    assert not {n for n in names if "credential" in n or "storage_gateway" in n and "get_" not in n}


def test_collection_lists_are_trimmed_under_data():
    shaped = shape_response(
        {"data": [{"id": "c", "display_name": "d", "secret": 1}], "has_next_page": False, "x": 1},
        entry("get_collection_list").spec.response,
    )
    assert shaped == {"has_next_page": False, "data": [{"id": "c", "display_name": "d"}]}


@pytest.fixture
def sdk(monkeypatch: pytest.MonkeyPatch) -> Mock:
    client = Mock()
    client.get_collection_list.return_value = Mock(data={"data": [{"id": "c"}]})
    client.get_collection.return_value = Mock(data={"id": "c"})
    client.create_collection.return_value = Mock(data={"id": "c2"})
    client.delete_collection.return_value = Mock(data={})
    client.create_role.return_value = Mock(data={"id": "r"})
    client.init = []

    def fake(ctx: Any, cls: Any, **init: Any) -> Mock:
        client.init.append((cls, init))
        return client

    monkeypatch.setattr("globus_sdk_mcp.core.get_client", fake)
    monkeypatch.setattr("globus_sdk_mcp.context.get_globus_app", lambda: Mock())
    return client


def connect(**config: Any) -> Client:
    warden = Warden(WardenConfig.model_validate(config))
    return Client(create_server(["gcs"], Policy(), warden), mode="legacy")


def refused(result: Any) -> bool:
    return result.is_error and "refused" in result.content[0].text


def rule(host: str, *access: str) -> dict[str, Any]:
    return {"resources": [{"gcs_endpoint": host, "access": list(access)}]}


def call(level: str, method: str, **arguments: Any) -> tuple[str, dict[str, Any]]:
    return f"call_{level}_method", {"method": G + method, "arguments": arguments}


@pytest.mark.anyio
async def test_the_client_is_built_for_the_host_and_the_host_is_not_sent_as_an_argument(sdk):
    async with connect() as c:
        result = await c.call_tool(
            "call_read_method",
            {"method": G + "get_collection_list", "arguments": {"gcs_address": HOST}},
        )
    assert not result.is_error
    assert sdk.init == [(globus_sdk.GCSClient, {"gcs_address": HOST})]
    sdk.get_collection_list.assert_called_once_with()


@pytest.mark.anyio
async def test_only_listed_hosts_get_a_token(sdk):
    async with connect(**rule(HOST, "read")) as c:
        assert not (
            await c.call_tool(G + "get_collection", {"gcs_address": HOST, "collection_id": "c"})
        ).is_error
        for host in (OTHER, f"https://{HOST}", f"{HOST}/x", f"{OTHER}#{HOST}", ""):
            result = await c.call_tool(
                "call_read_method",
                {"method": G + "get_collection_list", "arguments": {"gcs_address": host}},
            )
            assert refused(result), host
    assert len(sdk.init) == 1  # no client was even built for the others


@pytest.mark.anyio
async def test_host_names_match_regardless_of_case(sdk):
    async with connect(**rule(HOST.upper(), "read")) as c:
        assert not (
            await c.call_tool(
                "call_read_method",
                {"method": G + "get_collection_list", "arguments": {"gcs_address": HOST}},
            )
        ).is_error


@pytest.mark.anyio
async def test_managing_is_not_reading(sdk):
    create = call(
        "write", "create_collection", gcs_address=HOST, collection_data={"display_name": "d"}
    )
    delete = call("destructive", "delete_collection", gcs_address=HOST, collection_id="c")
    role = call("write", "create_role", gcs_address=HOST, data={"role": "collection:administrator"})
    async with connect(**rule(HOST, "read")) as c:
        for managing in (create, delete, role):
            assert refused(await c.call_tool(*managing))
    async with connect(**rule(HOST, "manage")) as c:
        for managing in (create, delete, role):
            assert not (await c.call_tool(*managing)).is_error
        assert refused(
            await c.call_tool(
                "call_read_method",
                {"method": G + "get_collection_list", "arguments": {"gcs_address": HOST}},
            )
        )


@pytest.mark.anyio
async def test_any_allows_every_host_at_its_access_level(sdk):
    async with connect(**rule("any", "read")) as c:
        assert not (
            await c.call_tool(
                "call_read_method",
                {"method": G + "get_collection_list", "arguments": {"gcs_address": OTHER}},
            )
        ).is_error
        create = call("write", "create_collection", gcs_address=OTHER, collection_data={})
        assert refused(await c.call_tool(*create))


@pytest.mark.anyio
async def test_nothing_is_checked_without_resources(sdk):
    async with connect() as c:
        assert not (
            await c.call_tool(
                "call_read_method",
                {"method": G + "get_collection_list", "arguments": {"gcs_address": OTHER}},
            )
        ).is_error


def test_grants_name_the_host_and_how_it_is_used():
    assert grants_for(entry("get_collection"), {"gcs_address": HOST, "collection_id": "c"}) == (
        Grant("gcs_endpoint", HOST, "read"),
    )
    assert grants_for(entry("delete_collection"), {"gcs_address": HOST}) == (
        Grant("gcs_endpoint", HOST, "manage"),
    )
    assert grants_for(entry("get_collection"), {"gcs_address": 5}) == (
        Grant("gcs_endpoint", "", "read"),
    )


def test_a_gcs_tool_must_declare_its_host():
    e = entry("create_collection")
    bare = ParamSpec(type="string", description="x", required=True)
    tool = e.spec.model_copy(update={"params": {**e.spec.params, "gcs_address": bare}})
    with pytest.raises(ValueError, match="needs a 'gcs_endpoint' declaration"):
        validate_tool(e.client_cls, e.method, tool, e.client_args)
