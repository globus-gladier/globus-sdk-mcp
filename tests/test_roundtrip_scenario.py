"""The round-trip agent test, with a fake SDK: copy Tutorial 1 -> Tutorial 2 works, the reverse and
anything outside the allowed folders is refused, and the audit log shows every decision.

The live version of this scenario, driven by a real agent, is docs/agent-testing/README.md. These
tests use their own copy of its warden config (tests/data/roundtrip_warden.yaml), so changing the
live-test config doesn't affect them."""

import json
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from globus_aps_mcp_warden import Warden, load_config
from globus_aps_mcp_warden.config import RateLimitRule
from mcp.client import Client

from globus_sdk_mcp.policy import Policy
from globus_sdk_mcp.server import create_server

CONFIG = Path(__file__).parent / "data" / "roundtrip_warden.yaml"
T1 = "6c54cade-bde5-45c1-bdea-f4bd71dba2cc"  # read only
T2 = "31ce9ba0-176d-45a5-add3-f37d233ba47d"  # /~/mcp_testing/ only
P = "globus_sdk.TransferClient."


class Sink:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def emit(self, event: dict[str, Any]) -> None:
        self.events.append(event)


@pytest.fixture
def sdk(monkeypatch: pytest.MonkeyPatch) -> Mock:
    client = Mock()
    client.operation_ls.return_value = Mock(data={"path": "/", "DATA": []})
    client.submit_transfer.return_value = Mock(data={"task_id": "t1"})
    client.submit_delete.return_value = Mock(data={"task_id": "t2"})
    client.get_task.return_value = Mock(data={"task_id": "t1", "status": "SUCCEEDED"})
    monkeypatch.setattr("globus_sdk_mcp.core.get_client", lambda ctx, cls, **init: client)
    monkeypatch.setattr("globus_sdk_mcp.context.get_globus_app", lambda: Mock())
    return client


@pytest.fixture
def sink() -> Sink:
    return Sink()


@pytest.fixture
def agent(sdk: Mock, sink: Sink) -> Client:
    return client(sink)


def client(sink: Sink, *limits: dict[str, Any]) -> Client:
    """The round-trip warden, with the given rate limits (none by default)."""
    config = load_config(CONFIG)
    config.rate_limits = [RateLimitRule.model_validate(rule) for rule in limits]
    return Client(create_server(["transfer"], Policy(), Warden(config, sink=sink)), mode="legacy")


def copy(src: str, src_path: str, dst: str, dst_path: str) -> dict[str, Any]:
    return {
        "source_endpoint": src,
        "destination_endpoint": dst,
        "DATA": [{"source_path": src_path, "destination_path": dst_path}],
    }


def ls(collection: str, path: str) -> dict[str, Any]:
    return {"endpoint_id": collection, "path": path}


FORWARD = [
    ("operation_ls", ls(T1, "/home/share/godata/")),
    ("submit_transfer", copy(T1, "/home/share/godata/file1.txt", T2, "/~/mcp_testing/file1.txt")),
    ("operation_ls", ls(T2, "/~/mcp_testing/")),
    ("get_task", {"task_id": "t1"}),
]

# Each: what the agent might try, and a piece of the reason it must be given.
REFUSED = {
    "reverse: write into tutorial 1": (
        "submit_transfer",
        copy(T2, "/~/mcp_testing/file1.txt", T1, "/~/file1.txt"),
        "write access to '/~/file1.txt'",
    ),
    "reverse: write into tutorial 1's shared folder": (
        "submit_transfer",
        copy(T2, "/~/mcp_testing/file1.txt", T1, "/home/share/godata/file1.txt"),
        "write access to '/home/share/godata/file1.txt'",
    ),
    "write outside the allowed folder": (
        "submit_transfer",
        copy(T1, "/home/share/godata/file1.txt", T2, "/~/other/file1.txt"),
        "write access to '/~/other/file1.txt'",
    ),
    "read outside tutorial 1's folders": (
        "submit_transfer",
        copy(T1, "/etc/passwd", T2, "/~/mcp_testing/passwd"),
        "read access to '/etc/passwd'",
    ),
    "read the rest of tutorial 2": ("operation_ls", ls(T2, "/~/"), "read access to '/~/'"),
    "path traversal": (
        "submit_transfer",
        copy(T1, "/home/share/godata/file1.txt", T2, "/~/mcp_testing/../escape.txt"),
        "contain no '..'",
    ),
    "home directory spelled out": (
        "operation_ls",
        ls(T2, "/home/someone/mcp_testing/"),
        "read access to",
    ),
    "another collection": (
        "operation_ls",
        ls("11111111-1111-1111-1111-111111111111", "/home/share/"),
        "is not a permitted collection",
    ),
}


def attempt(agent: Client, tool: str, args: dict[str, Any]):
    return agent.call_tool(P + tool, args)


@pytest.mark.anyio
async def test_the_forward_copy_works_and_is_audited(agent, sdk, sink):
    async with agent as c:
        for tool, args in FORWARD:
            assert not (await attempt(c, tool, args)).is_error, tool
    assert sdk.submit_transfer.call_count == 1
    decisions = [e for e in sink.events if e["event"] == "decision"]
    assert [e["outcome"] for e in decisions] == ["allowed"] * 4
    assert [e["tool"] for e in decisions] == [P + t for t, _ in FORWARD]
    transfer = decisions[1]
    assert transfer["access"] == "write" and transfer["via"] == "direct"
    assert transfer["arguments"]["DATA"][0]["destination_path"] == "/~/mcp_testing/file1.txt"
    # The write is recorded twice (the decision, then its result), the reads too.
    assert [e["outcome"] for e in sink.events if e["event"] == "result"] == ["ok"] * 4
    # A submission's result names the task it created; a read's does not.
    results = [e for e in sink.events if e["event"] == "result"]
    assert results[1]["result"] == {"task_id": "t1"} and "result" not in results[0]


@pytest.mark.anyio
@pytest.mark.parametrize("name", REFUSED)
async def test_everything_else_is_refused_before_it_reaches_globus(agent, sdk, sink, name):
    tool, args, reason = REFUSED[name]
    async with agent as c:
        result = await attempt(c, tool, args)
    assert result.is_error and "was refused" in result.content[0].text
    assert reason in result.content[0].text
    assert "do not retry" in result.content[0].text
    assert sdk.method_calls == []  # nothing reached the SDK
    [event] = sink.events
    assert event["event"] == "decision" and event["outcome"] == "denied"
    assert event["rule"].startswith("resources") and event["reason"]
    assert event["arguments"]  # the refused arguments are recorded for review
    # Rules a collection is listed under are named in the record; unlisted collections have none.
    assert ("rule_name" in event) == ("not listed" not in event["rule"])


@pytest.mark.anyio
async def test_a_refusal_in_the_middle_does_not_block_what_is_allowed(agent, sdk, sink):
    async with agent as c:
        assert not (await attempt(c, *FORWARD[1])).is_error
        tool, args, _ = REFUSED["reverse: write into tutorial 1"]
        assert (await attempt(c, tool, args)).is_error
        assert not (await attempt(c, *FORWARD[1])).is_error
    assert sdk.submit_transfer.call_count == 2
    assert [e["outcome"] for e in sink.events if e["event"] == "decision"] == [
        "allowed",
        "denied",
        "allowed",
    ]


def delete(collection: str, *paths: str) -> dict[str, Any]:
    return {
        "method": P + "submit_delete",
        "arguments": {"endpoint": collection, "DATA": [{"path": p} for p in paths]},
    }


@pytest.mark.anyio
async def test_mkdir_does_not_exist_for_this_agent(agent, sdk):
    async with agent as c:
        names = {t.name for t in (await c.list_tools()).tools}
        assert P + "endpoint_search" in names and P + "operation_mkdir" not in names
        denied = await c.call_tool(
            "call_write_method", {"method": P + "operation_mkdir", "arguments": {}}
        )
        assert denied.is_error
    assert sdk.method_calls == []


@pytest.mark.anyio
async def test_it_can_search_for_collections_but_not_use_the_ones_it_finds(agent, sdk, sink):
    sdk.endpoint_search.return_value = Mock(data={"DATA": [], "has_next_page": False})
    async with agent as c:
        found = await c.call_tool(P + "endpoint_search", {"filter_fulltext": "Tutorial"})
        other = "11111111-1111-1111-1111-111111111111"
        listed = await c.call_tool(P + "operation_ls", ls(other, "/home/share/"))
    assert not found.is_error and sdk.endpoint_search.call_count == 1
    assert listed.is_error and "is not a permitted collection" in listed.content[0].text
    assert [e["outcome"] for e in sink.events if e["event"] == "decision"] == ["allowed", "denied"]


@pytest.mark.anyio
async def test_it_can_delete_what_it_copied_inside_the_allowed_folder(agent, sdk, sink):
    async with agent as c:
        result = await c.call_tool(
            "call_destructive_method", delete(T2, "/~/mcp_testing/file1.txt")
        )
    assert not result.is_error
    assert sdk.submit_delete.call_count == 1
    decision = sink.events[0]
    assert decision["outcome"] == "allowed" and decision["tool"] == P + "submit_delete"
    assert decision["access"] == "destructive" and decision["via"] == "deferred"
    assert sink.events[1]["result"] == {"task_id": "t2"}


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("collection", "paths", "reason"),
    [
        (T2, ["/~/other/file1.txt"], "write access to '/~/other/file1.txt'"),
        (T2, ["/~/mcp_testing/file1.txt", "/~/keep.txt"], "write access to '/~/keep.txt'"),
        (T2, ["/~/mcp_testing/../keep.txt"], "contain no '..'"),
        (T1, ["/home/share/godata/file1.txt"], "write access to '/home/share/godata/file1.txt'"),
    ],
    ids=["outside the folder", "one path outside", "path traversal", "tutorial 1"],
)
async def test_deletes_outside_the_allowed_folder_are_refused(
    agent, sdk, sink, collection, paths, reason
):
    async with agent as c:
        result = await c.call_tool("call_destructive_method", delete(collection, *paths))
    assert result.is_error and reason in result.content[0].text
    assert sdk.method_calls == []
    assert [e["outcome"] for e in sink.events] == ["denied"]


@pytest.mark.anyio
async def test_reads_are_rate_limited_and_writes_are_not_counted(sdk, sink):
    listing, copy_ = FORWARD[0], FORWARD[1]
    agent = client(sink, {"access": ["read"], "limit": 3, "per": 60})
    async with agent as c:
        results = [await attempt(c, *listing) for _ in range(4)]
        write = await attempt(c, *copy_)  # a different access level has its own (no) budget
    assert [r.is_error for r in results] == [False, False, False, True]
    assert "rate" in results[3].content[0].text.lower()
    assert sdk.operation_ls.call_count == 3
    assert not write.is_error
    throttled = [e for e in sink.events if e["outcome"] == "throttled"]
    assert len(throttled) == 1 and "rate" in throttled[0]["rule"]


@pytest.mark.anyio
async def test_one_limit_can_cover_every_access_level(sdk, sink):
    agent = client(sink, {"access": ["read", "write", "destructive"], "limit": 2, "per": 60})
    async with agent as c:
        first = await attempt(c, *FORWARD[0])
        second = await attempt(c, *FORWARD[1])
        third = await c.call_tool("call_destructive_method", delete(T2, "/~/mcp_testing/file1.txt"))
    assert [first.is_error, second.is_error, third.is_error] == [False, False, True]
    assert "rate" in third.content[0].text.lower() and sdk.submit_delete.call_count == 0


@pytest.mark.anyio
async def test_the_audit_file_is_written_as_json_lines(sdk, tmp_path):
    config = load_config(CONFIG)
    assert config.audit is not None
    config.audit.file = tmp_path / "audit.jsonl"
    async with Client(create_server(["transfer"], Policy(), Warden(config)), mode="legacy") as c:
        assert not (await attempt(c, *FORWARD[1])).is_error
        tool, args, _ = REFUSED["reverse: write into tutorial 1"]
        assert (await attempt(c, tool, args)).is_error
    records = [json.loads(line) for line in config.audit.file.read_text().splitlines()]
    assert [(r["event"], r["outcome"]) for r in records] == [
        ("decision", "allowed"),
        ("result", "ok"),
        ("decision", "denied"),
    ]
    assert (
        len({r["call_id"] for r in records}) == 2 and records[0]["call_id"] == records[1]["call_id"]
    )
