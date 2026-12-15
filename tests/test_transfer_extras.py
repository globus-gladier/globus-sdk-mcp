"""Transfer's file/task extras, bookmarks, sharing and tunnels: levels, builders and path rules."""

from typing import Any
from unittest.mock import Mock

import pytest
from globus_aps_mcp_warden import Warden, WardenConfig
from mcp.client import Client

from globus_sdk_mcp.catalog import load_catalog
from globus_sdk_mcp.policy import Policy
from globus_sdk_mcp.server import create_server
from globus_sdk_mcp.services.transfer import builders

T = "globus_sdk.TransferClient."
CATALOG = load_catalog(["transfer"])

LEVELS = {
    "operation_stat": "read",
    "operation_rename": "write",
    "task_successful_transfers": "read",
    "task_skipped_errors": "read",
    "task_pause_info": "read",
    "update_task": "write",
    "my_effective_pause_rule_list": "read",
    "endpoint_server_list": "read",
    "get_endpoint_server": "read",
    "bookmark_list": "read",
    "get_bookmark": "read",
    "create_bookmark": "write",
    "update_bookmark": "write",
    "delete_bookmark": "write",
    "my_shared_endpoint_list": "read",
    "get_shared_endpoint_list": "read",
    "create_shared_endpoint": "write",
    "endpoint_acl_list": "read",
    "get_endpoint_acl_rule": "read",
    "add_endpoint_acl_rule": "write",
    "update_endpoint_acl_rule": "write",
    "delete_endpoint_acl_rule": "destructive",
    "endpoint_role_list": "read",
    "get_endpoint_role": "read",
    "add_endpoint_role": "write",
    "delete_endpoint_role": "destructive",
    "update_endpoint": "write",
    "delete_endpoint": "destructive",
    "list_tunnels": "read",
    "get_tunnel": "read",
    "get_tunnel_events": "read",
    "get_stream_access_point": "read",
    "create_tunnel": "write",
    "update_tunnel": "write",
    "delete_tunnel": "destructive",
}
UNCHECKED = {
    "update_endpoint_acl_rule", "delete_endpoint_acl_rule", "add_endpoint_role",
    "delete_endpoint_role", "update_endpoint", "delete_endpoint",
    "create_tunnel", "update_tunnel", "delete_tunnel",
}  # fmt: skip


def test_levels_and_what_cannot_be_checked():
    for method, level in LEVELS.items():
        assert CATALOG[T + method].spec.access == level, method
        assert CATALOG[T + method].spec.expose == "deferred", method
    assert {e.method for e in CATALOG.values() if e.spec.unchecked} == UNCHECKED
    assert "endpoint_manager_task_list" not in {e.method for e in CATALOG.values()}


def test_builders_make_the_api_documents():
    assert builders.bookmark("c", "/p/", "n") == {
        "bookmark_data": {"endpoint_id": "c", "path": "/p/", "name": "n"}
    }
    assert builders.task_update("t", label="x") == {"task_id": "t", "data": {"label": "x"}}
    share = builders.shared_endpoint("h", "/d/", "Shared")["data"]
    assert share["DATA_TYPE"] == "shared_endpoint" and share["host_path"] == "/d/"
    rule = builders.acl_rule("e", "/d/", "identity", "r", principal="u")["rule_data"]
    assert rule == {
        "DATA_TYPE": "access", "path": "/d/", "principal_type": "identity",
        "principal": "u", "permissions": "r",
    }  # fmt: skip
    t = builders.tunnel("a", "b", label="l")["data"]["data"]
    assert t["type"] == "Tunnel" and t["attributes"]["label"] == "l"
    stop = builders.tunnel_stop("x")["update_doc"]
    assert stop["data"]["attributes"] == {"state": "STOPPING"}


@pytest.fixture
def sdk(monkeypatch: pytest.MonkeyPatch) -> Mock:
    client = Mock()
    for name in LEVELS:
        getattr(client, name).return_value = Mock(data={"code": "Ok", "message": "m"})
    monkeypatch.setattr("globus_sdk_mcp.core.get_client", lambda ctx, cls, **init: client)
    monkeypatch.setattr("globus_sdk_mcp.context.get_globus_app", lambda: Mock())
    return client


def connect(**config: Any) -> Client:
    warden = Warden(WardenConfig.model_validate(config))
    return Client(create_server(["transfer"], Policy(), warden), mode="legacy")


def call(method: str, **arguments: Any) -> tuple[str, dict[str, Any]]:
    level = LEVELS[method]
    return f"call_{level}_method", {"method": T + method, "arguments": arguments}


def refused(result: Any) -> bool:
    return result.is_error and "refused" in result.content[0].text


PATHS = {"resources": [{"collection": "g1", "read": ["/pub/"], "write": ["/pub/"]}]}


@pytest.mark.anyio
async def test_sharing_a_path_is_checked_as_a_write(sdk):
    def add(path: str):
        return call(
            "add_endpoint_acl_rule", endpoint_id="g1", path=path,
            principal_type="identity", principal="u", permissions="r",
        )  # fmt: skip

    async with connect(**PATHS) as c:
        assert not (await c.call_tool(*add("/pub/x/"))).is_error
        assert refused(await c.call_tool(*add("/private/")))
    assert sdk.add_endpoint_acl_rule.call_count == 1
    assert sdk.add_endpoint_acl_rule.call_args.kwargs["rule_data"]["path"] == "/pub/x/"


@pytest.mark.anyio
async def test_creating_a_share_and_renaming_follow_the_path_rules(sdk):
    share = lambda p: call(  # noqa: E731
        "create_shared_endpoint", host_endpoint="g1", host_path=p, display_name="s"
    )
    rename = lambda a, b: call("operation_rename", endpoint_id="g1", oldpath=a, newpath=b)  # noqa: E731
    async with connect(**PATHS) as c:
        assert not (await c.call_tool(*share("/pub/"))).is_error
        assert refused(await c.call_tool(*share("/etc/")))
        assert not (await c.call_tool(*rename("/pub/a", "/pub/b"))).is_error
        assert refused(await c.call_tool(*rename("/pub/a", "/private/b")))
        assert refused(await c.call_tool(*rename("/private/a", "/pub/b")))


@pytest.mark.anyio
async def test_unchecked_methods_run_without_resources_and_are_refused_with_them(sdk):
    calls = {
        "update_endpoint_acl_rule": {"endpoint_id": "g1", "rule_id": "r", "permissions": "rw"},
        "delete_endpoint_acl_rule": {"endpoint_id": "g1", "rule_id": "r"},
        "add_endpoint_role": {
            "endpoint_id": "g1",
            "principal_type": "identity",
            "principal": "u",
            "role": "administrator",
        },
        "delete_endpoint_role": {"endpoint_id": "g1", "role_id": "r"},
        "update_endpoint": {"endpoint_id": "g1", "data": {"public": True}},
        "delete_endpoint": {"endpoint_id": "g1"},
        "create_tunnel": {
            "initiator_stream_access_point": "a",
            "listener_stream_access_point": "b",
        },
        "update_tunnel": {"tunnel_id": "t"},
        "delete_tunnel": {"tunnel_id": "t"},
    }
    assert set(calls) == UNCHECKED
    for method, args in calls.items():
        async with connect() as c:
            assert not (await c.call_tool(*call(method, **args))).is_error, method
        for config in (PATHS, {"resources": []}):
            async with connect(**config) as c:
                denied = await c.call_tool(*call(method, **args))
                assert refused(denied) and "can't be checked" in denied.content[0].text, method
    assert sdk.update_tunnel.call_args.kwargs["update_doc"]["data"]["type"] == "Tunnel"


@pytest.mark.anyio
async def test_reads_and_bookmarks_work_under_path_rules(sdk):
    async with connect(**PATHS) as c:
        assert not (await c.call_tool(*call("list_tunnels"))).is_error
        assert not (await c.call_tool(*call("endpoint_acl_list", endpoint_id="g1"))).is_error
        mark = call("create_bookmark", collection_id="g1", path="/pub/", name="n")
        assert not (await c.call_tool(*mark)).is_error
        other = call("create_bookmark", collection_id="g1", path="/private/", name="n")
        assert refused(await c.call_tool(*other))
