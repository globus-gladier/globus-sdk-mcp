"""The Globus Auth tools: identity lookups only."""

from typing import Any
from unittest.mock import Mock

import globus_sdk
import pytest
from globus_aps_mcp_warden import Warden, WardenConfig
from mcp.client import Client

from globus_sdk_mcp.catalog import entry_id, load_catalog, validate_tool
from globus_sdk_mcp.core import shape_response
from globus_sdk_mcp.policy import Policy
from globus_sdk_mcp.server import create_server

A = "globus_sdk.AuthClient."
CATALOG = load_catalog(["auth"])


def entry(method: str):
    return CATALOG[entry_id(globus_sdk.AuthClient, method)]


@pytest.mark.parametrize("e", CATALOG.values(), ids=lambda e: e.id)
def test_yaml_matches_installed_sdk(e):
    validate_tool(e.client_cls, e.method, e.spec, e.client_args)


def test_only_basic_read_lookups_are_exposed():
    assert {e.method: (e.spec.access, e.spec.expose) for e in CATALOG.values()} == {
        "userinfo": ("read", "direct"),
        "get_identities": ("read", "deferred"),
        "get_identity_providers": ("read", "deferred"),
    }


def test_provisioning_identities_is_not_offered():
    assert "provision" not in entry("get_identities").fields
    assert "provision" not in entry("get_identities").spec.params


def test_identities_are_trimmed_under_their_key():
    shaped = shape_response(
        {"identities": [{"id": "i", "username": "u@x.org", "email": None, "extra": 1}]},
        entry("get_identities").spec.response,
    )
    assert shaped == {"data": [{"id": "i", "username": "u@x.org", "email": None}]}


@pytest.fixture
def sdk(monkeypatch: pytest.MonkeyPatch) -> Mock:
    client = Mock()
    client.userinfo.return_value = Mock(
        data={"sub": "i", "preferred_username": "u@x.org", "identity_set": [{}]}
    )
    client.get_identities.return_value = Mock(data={"identities": [{"id": "i"}]})
    client.get_identity_providers.return_value = Mock(
        data={"identity_providers": [{"id": "p", "name": "N", "domains": ["x.org"]}]}
    )
    monkeypatch.setattr("globus_sdk_mcp.core.get_client", lambda ctx, cls, **init: client)
    monkeypatch.setattr("globus_sdk_mcp.context.get_globus_app", lambda: Mock())
    return client


def connect(**config: Any) -> Client:
    warden = Warden(WardenConfig.model_validate(config))
    return Client(create_server(["auth"], Policy(), warden), mode="legacy")


@pytest.mark.anyio
async def test_userinfo_and_lookup_pass_arguments_through(sdk):
    async with connect() as c:
        who = await c.call_tool(A + "userinfo", {})
        found = await c.call_tool(
            "call_read_method",
            {"method": A + "get_identities", "arguments": {"usernames": "a@x.org,b@x.org"}},
        )
    assert not who.is_error and not found.is_error
    assert "identity_set" not in who.content[0].text  # trimmed unless asked for
    sdk.get_identities.assert_called_once_with(usernames="a@x.org,b@x.org")


@pytest.mark.anyio
async def test_identity_providers_are_found_through_the_deferred_tools(sdk):
    async with connect() as c:
        result = await c.call_tool(
            "call_read_method",
            {"method": A + "get_identity_providers", "arguments": {"domains": "x.org"}},
        )
    assert not result.is_error
    sdk.get_identity_providers.assert_called_once_with(domains="x.org")


@pytest.mark.anyio
async def test_a_warden_allowlist_can_leave_identity_lookups_out(sdk):
    allow = {"allow": [{"tools": [A + "userinfo"]}]}
    async with connect(**allow) as c:
        assert not (await c.call_tool(A + "userinfo", {})).is_error
        assert (
            await c.call_tool(
                "call_read_method", {"method": A + "get_identities", "arguments": {"ids": "i"}}
            )
        ).is_error
        names = {t.name for t in (await c.list_tools()).tools}
    assert A + "get_identities" not in names
    assert sdk.get_identities.call_count == 0
