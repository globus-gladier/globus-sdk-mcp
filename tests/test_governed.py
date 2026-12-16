"""Warden on the Globus server, end to end through a real MCP client session."""

import json
from collections.abc import Callable
from typing import Any
from unittest.mock import Mock

import pytest
from globus_aps_mcp_warden import Warden, WardenConfig
from mcp.client import Client
from mcp.types import ElicitResult

from globus_sdk_mcp.policy import Policy
from globus_sdk_mcp.server import create_server

P = "globus_sdk.TransferClient."
DELETE = {
    "method": P + "submit_delete",
    "arguments": {"endpoint": "e", "DATA": [{"path": "/old"}]},
}


class Sink:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def emit(self, event: dict[str, Any]) -> None:
        self.events.append(event)


@pytest.fixture
def sdk(monkeypatch: pytest.MonkeyPatch) -> Mock:
    """The fake TransferClient every tool call reaches."""
    client = Mock()
    client.get_task.return_value = Mock(data={"task_id": "t1", "status": "ACTIVE"})
    client.get_endpoint.return_value = Mock(data={"id": "e"})
    client.submit_delete.return_value = Mock(data={"task_id": "t2"})
    monkeypatch.setattr("globus_sdk_mcp.core.get_client", lambda ctx, cls: client)
    monkeypatch.setattr("globus_sdk_mcp.context.get_globus_app", lambda: Mock())
    return client


def server(sink: Sink | None = None, **config: Any):
    warden = Warden(WardenConfig.model_validate(config), sink=sink)
    return create_server(["transfer"], Policy(), warden)


def answers(*replies: bool) -> tuple[Callable[..., Any], list[str]]:
    """An elicitation callback that answers in order, recording what it was asked."""
    asked: list[str] = []
    queue = list(replies)

    async def callback(ctx: Any, params: Any) -> ElicitResult:
        asked.append(params.message)
        return ElicitResult(action="accept", content={"approve": queue.pop(0)})

    return callback, asked


def client_for(mcp: Any, callback: Callable[..., Any] | None = None) -> Client:
    # "legacy" does a real handshake, which gives the server a channel to ask the user questions.
    return Client(mcp, mode="legacy", elicitation_callback=callback)


def text(result: Any) -> str:
    return result.content[0].text


@pytest.mark.anyio
async def test_unconfigured_server_has_no_interceptor():
    assert create_server(["transfer"])._lowlevel_server.extensions == {}


@pytest.mark.anyio
async def test_deny_hides_the_tool_everywhere_and_says_so(sdk):
    mcp = server(deny=[{"tools": [P + "submit_delete", P + "submit_transfer"]}])
    async with client_for(mcp) as c:
        names = {t.name for t in (await c.list_tools()).tools}
        listing = await c.call_tool("list_methods", {})
        assert P + "submit_transfer" not in names
        assert "submit_delete" not in text(listing)
        assert "intentionally unavailable" in c.instructions


@pytest.mark.anyio
async def test_direct_and_deferred_calls_are_audited_under_the_real_method(sdk):
    sink = Sink()
    async with client_for(server(sink, audit={})) as c:
        await c.call_tool(P + "get_task", {"task_id": "t1"})
        await c.call_tool(
            "call_read_method",
            {"method": P + "get_endpoint", "arguments": {"endpoint_id": "e"}},
        )
        await c.call_tool("list_methods", {})
    decisions = [e for e in sink.events if e["event"] == "decision"]
    assert [(e["tool"], e["via"]) for e in decisions] == [
        (P + "get_task", "direct"),
        (P + "get_endpoint", "deferred"),
        ("list_methods", "direct"),
    ]
    assert decisions[0]["arguments"] == {"task_id": "t1"}
    assert all(e["outcome"] == "ok" for e in sink.events if e["event"] == "result")


@pytest.mark.anyio
async def test_tool_errors_are_audited_as_errors(sdk):
    sdk.get_task.side_effect = RuntimeError("boom")
    sink = Sink()
    async with client_for(server(sink, audit={})) as c:
        result = await c.call_tool(P + "get_task", {"task_id": "t1"})
    assert result.is_error
    assert sink.events[-1]["event"] == "result" and sink.events[-1]["outcome"] == "error"


@pytest.mark.anyio
async def test_rate_limit_covers_direct_and_deferred_paths(sdk):
    mcp = server(rate_limits=[{"access": ["read"], "limit": 2, "per": 60}])
    async with client_for(mcp) as c:
        await c.call_tool(P + "get_task", {"task_id": "t"})
        await c.call_tool("list_methods", {})
        blocked = await c.call_tool(
            "call_read_method", {"method": P + "get_endpoint", "arguments": {"endpoint_id": "e"}}
        )
    assert blocked.is_error and "Rate limit reached" in text(blocked)
    assert sdk.get_endpoint.call_count == 0


@pytest.mark.anyio
async def test_approval_shows_real_arguments_and_gates_the_sdk_call(sdk):
    callback, asked = answers(False, True)
    mcp = server(require_approval=[{"access": ["destructive"]}])
    async with client_for(mcp, callback) as c:
        declined = await c.call_tool("call_destructive_method", DELETE)
        assert declined.is_error and "declined" in text(declined)
        assert sdk.submit_delete.call_count == 0
        approved = await c.call_tool("call_destructive_method", DELETE)
        assert not approved.is_error and sdk.submit_delete.call_count == 1
    assert P + "submit_delete" in asked[0] and "/old" in asked[0]
    assert "Globus SDK MCP Delete" in asked[0]  # defaults are shown, not just what the model sent


@pytest.mark.anyio
async def test_client_that_cannot_be_asked_cannot_approve(sdk):
    mcp = server(require_approval=[{"access": ["destructive"]}])
    async with Client(mcp) as c:  # default in-process client: no channel back to a user
        result = await c.call_tool("call_destructive_method", DELETE)
    assert result.is_error and "not run" in text(result)
    assert sdk.submit_delete.call_count == 0


@pytest.mark.anyio
async def test_a_call_that_cannot_be_resolved_is_judged_by_its_meta_tool(sdk):
    callback, asked = answers(False)
    mcp = server(require_approval=[{"access": ["destructive"]}])
    bogus = {"method": P + "no_such_method", "arguments": {}}
    async with client_for(mcp, callback) as c:
        result = await c.call_tool("call_destructive_method", bogus)
    assert result.is_error and "declined" in text(result)
    assert asked and "call_destructive_method" in asked[0]  # the user is still asked


@pytest.mark.anyio
async def test_audit_log_never_holds_the_secret_free_text_of_errors(sdk, tmp_path):
    log = tmp_path / "audit.jsonl"
    sdk.get_task.side_effect = RuntimeError("super-secret-token")
    async with client_for(server(audit={"file": str(log)})) as c:
        await c.call_tool(P + "get_task", {"task_id": "t1"})
    records = [json.loads(line) for line in log.read_text().splitlines()]
    assert [r["event"] for r in records] == ["decision", "result"]
    assert "super-secret-token" not in log.read_text()


TASKS_ONLY = {
    "allow": [{"tools": [P + "get_task", P + "task_list", P + "task_event_list"]}],
}


@pytest.mark.anyio
async def test_allowlist_leaves_only_the_listed_methods(sdk):
    async with client_for(server(**TASKS_ONLY)) as c:
        names = {t.name.removeprefix(P) for t in (await c.list_tools()).tools}
        assert names == {"get_task", "task_list", "task_event_list"}  # no meta tools either
        assert not (await c.call_tool(P + "get_task", {"task_id": "t1"})).is_error
        for blocked in ("submit_transfer", "operation_ls", "endpoint_search"):
            result = await c.call_tool(P + blocked, {})
            assert result.is_error and "Unknown tool" in text(result)


@pytest.mark.anyio
async def test_an_allowlisted_method_is_refused_if_the_ceiling_forbids_it(sdk):
    mcp = server(allow=[{"tools": [P + "submit_delete"]}], max_access="write")
    async with client_for(mcp) as c:
        names = {t.name for t in (await c.list_tools()).tools}
    assert names == set()


@pytest.mark.anyio
async def test_allowing_a_deferred_method_without_the_discovery_tools_warns(sdk, capsys):
    server(allow=[{"tools": [P + "get_endpoint"]}])
    assert "cannot discover them" in capsys.readouterr().err
    server(allow=[{"tools": [P + "get_endpoint", "list_methods", "describe_method"]}])
    assert capsys.readouterr().err == ""


@pytest.mark.anyio
async def test_instructions_warn_about_approvals_and_limits_only_when_configured(sdk):
    async with client_for(server()) as c:
        assert "approval" not in c.instructions and "rate limited" not in c.instructions
    configured = server(
        require_approval=[{"access": ["destructive"]}],
        rate_limits=[{"tools": ["*"], "limit": 5, "per": 60}],
    )
    async with client_for(configured) as c:
        assert "user's approval" in c.instructions and "rate limited" in c.instructions
