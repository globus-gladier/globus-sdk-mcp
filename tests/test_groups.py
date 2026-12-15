"""The Groups tools (the current v2 API only) and the warden's group rules."""

from typing import Any
from unittest.mock import Mock

import globus_sdk
import pytest
from globus_aps_mcp_warden import Grant, Warden, WardenConfig
from mcp.client import Client

from globus_sdk_mcp.catalog import available_services, entry_id, load_catalog, validate_tool
from globus_sdk_mcp.policy import Policy
from globus_sdk_mcp.resolver import grants_for
from globus_sdk_mcp.server import create_server
from globus_sdk_mcp.spec import ParamSpec

G1 = "11111111-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
G2 = "22222222-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
P = "globus_sdk.GroupsClient."
CATALOG = load_catalog(["groups"])


def entry(method: str):
    return CATALOG[entry_id(globus_sdk.GroupsClient, method)]


@pytest.mark.parametrize("e", CATALOG.values(), ids=lambda e: e.id)
def test_yaml_matches_installed_sdk(e):
    validate_tool(e.client_cls, e.method, e.spec, e.client_args)


def test_only_the_current_groups_api_is_supported():
    assert "groups" in available_services()
    assert {e.client_cls for e in CATALOG.values()} == {globus_sdk.GroupsClient}
    # The SDK has no client for the legacy API, so there is nothing else to load.
    assert not [n for n in dir(globus_sdk) if "legacy" in n.lower() and "group" in n.lower()]


def test_what_is_exposed_and_how():
    assert {e.method: (e.spec.access, e.spec.expose) for e in CATALOG.values()} == {
        "get_my_groups": ("read", "deferred"),
        "get_group": ("read", "direct"),
        "get_group_policies": ("read", "deferred"),
        "get_membership_fields": ("read", "deferred"),
        "create_group": ("write", "deferred"),
        "update_group": ("write", "deferred"),
        "set_group_policies": ("write", "deferred"),
        "set_membership_fields": ("write", "deferred"),
        "batch_membership_action": ("write", "deferred"),
        "delete_group": ("destructive", "deferred"),
    }


def test_each_tool_declares_how_it_uses_its_group():
    marks = {
        e.method: {p.group for p in e.spec.params.values() if p.group} for e in CATALOG.values()
    }
    assert marks["get_my_groups"] == set() and marks["create_group"] == set()
    assert marks["batch_membership_action"] == {"members"}
    assert marks["get_group"] == {"read"}
    for method in ("update_group", "set_group_policies", "set_membership_fields", "delete_group"):
        assert marks[method] == {"manage"}, method
    assert entry("create_group").spec.creates == "group"


@pytest.fixture
def sdk(monkeypatch: pytest.MonkeyPatch) -> Mock:
    client = Mock()
    client.get_my_groups.return_value = Mock(
        data=[{"id": G1, "name": "n", "my_memberships": [], "internal": 1}]
    )
    client.get_group.return_value = Mock(data={"id": G1, "name": "n"})
    client.create_group.return_value = Mock(data={"id": G2})
    for method in ("update_group", "set_group_policies", "batch_membership_action", "delete_group"):
        getattr(client, method).return_value = Mock(data={"ok": True})
    monkeypatch.setattr("globus_sdk_mcp.core.get_client", lambda ctx, cls, **init: client)
    monkeypatch.setattr("globus_sdk_mcp.context.get_globus_app", lambda: Mock())
    return client


def connect(**config: Any) -> Client:
    warden = Warden(WardenConfig.model_validate(config))
    return Client(create_server(["groups"], Policy(), warden), mode="legacy")


def refused(result: Any) -> bool:
    return result.is_error and "refused" in result.content[0].text


def deferred(level: str, method: str, **arguments: Any) -> tuple[str, dict[str, Any]]:
    return f"call_{level}_method", {"method": P + method, "arguments": arguments}


def rule(group: str, *access: str) -> dict[str, Any]:
    return {"resources": [{"group": group, "access": list(access)}]}


MEMBERS = deferred(
    "write", "batch_membership_action", group_id=G1, actions={"invite": [{"identity_id": "i"}]}
)
UPDATE = deferred("write", "update_group", group_id=G1, data={"name": "x"})
DELETE = deferred("destructive", "delete_group", group_id=G1)


@pytest.mark.anyio
async def test_my_groups_comes_back_as_a_trimmed_list(sdk):
    async with connect() as c:
        result = await c.call_tool(
            "call_read_method",
            {"method": P + "get_my_groups", "arguments": {"statuses": "active,invited"}},
        )
    assert not result.is_error and "internal" not in result.content[0].text
    sdk.get_my_groups.assert_called_once_with(statuses="active,invited")


@pytest.mark.anyio
async def test_reading_needs_read_access_to_that_group(sdk):
    async with connect(**rule(G1, "read")) as c:
        assert not (await c.call_tool(P + "get_group", {"group_id": G1})).is_error
        assert refused(await c.call_tool(P + "get_group", {"group_id": G2}))
        # my_groups lists only the user's own groups and has no group id to check
        assert not (
            await c.call_tool("call_read_method", {"method": P + "get_my_groups", "arguments": {}})
        ).is_error


@pytest.mark.anyio
async def test_the_three_access_levels_are_separate(sdk):
    async with connect(**rule(G1, "read")) as c:
        assert refused(await c.call_tool(*MEMBERS))
        assert refused(await c.call_tool(*UPDATE))
    async with connect(**rule(G1, "members")) as c:
        assert not (await c.call_tool(*MEMBERS)).is_error
        assert refused(await c.call_tool(*UPDATE))
        assert refused(await c.call_tool(P + "get_group", {"group_id": G1}))
    async with connect(**rule(G1, "manage")) as c:
        assert not (await c.call_tool(*UPDATE)).is_error
        assert not (await c.call_tool(*DELETE)).is_error
        assert refused(await c.call_tool(*MEMBERS))
    assert sdk.batch_membership_action.call_count == 1 and sdk.delete_group.call_count == 1


@pytest.mark.anyio
async def test_creating_a_group_needs_manage_on_any(sdk):
    create = deferred("write", "create_group", data={"name": "n", "description": "d"})
    for config in (rule(G1, "manage"), rule("any", "read", "members"), {"resources": []}):
        async with connect(**config) as c:
            assert refused(await c.call_tool(*create)), config
    assert sdk.create_group.call_count == 0
    async with connect(**rule("any", "manage")) as c:
        assert not (await c.call_tool(*create)).is_error


@pytest.mark.anyio
async def test_without_resources_nothing_is_checked(sdk):
    async with connect() as c:
        assert not (await c.call_tool(*MEMBERS)).is_error


def test_grants_name_the_group_and_how_it_is_used():
    assert grants_for(entry("batch_membership_action"), {"group_id": G1, "actions": {}}) == (
        Grant("group", G1, "members"),
    )
    assert grants_for(entry("create_group"), {"data": {}}) == (
        Grant("group", "<new group>", "manage"),
    )
    assert grants_for(entry("get_my_groups"), {}) == ()


def test_a_group_id_without_a_declaration_fails_at_startup():
    e = entry("update_group")
    bare = ParamSpec(type="string", description="x", required=True)
    tool = e.spec.model_copy(update={"params": {**e.spec.params, "group_id": bare}})
    with pytest.raises(ValueError, match="needs a 'group' declaration"):
        validate_tool(e.client_cls, e.method, tool)


def test_a_create_group_tool_must_declare_what_it_creates():
    e = entry("create_group")
    with pytest.raises(ValueError, match="needs a 'creates' declaration"):
        validate_tool(e.client_cls, e.method, e.spec.model_copy(update={"creates": None}))
