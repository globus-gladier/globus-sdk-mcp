"""The Timers tools: schedules, and the path, flow and unchecked-payload rules."""

from typing import Any
from unittest.mock import Mock

import globus_sdk
import pytest
from globus_aps_mcp_warden import Warden, WardenConfig
from mcp.client import Client
from mcp.server.mcpserver.exceptions import ToolError

from globus_sdk_mcp.catalog import load_catalog, validate_tool
from globus_sdk_mcp.policy import Policy
from globus_sdk_mcp.server import create_server
from globus_sdk_mcp.services.timers.builders import flow_timer, schedule, transfer_timer

T = "globus_sdk.TimersClient."
FLOW = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
OTHER_FLOW = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
CATALOG = load_catalog(["timers"])


@pytest.mark.parametrize("e", CATALOG.values(), ids=lambda e: e.id)
def test_yaml_matches_installed_sdk(e):
    validate_tool(e.client_cls, e.method, e.spec, e.client_args)


def test_what_is_exposed_and_how():
    assert {e.method: (e.spec.access, e.sdk_method) for e in CATALOG.values()} == {
        "create_transfer_timer": ("write", "create_timer"),
        "create_flow_timer": ("write", "create_timer"),
        "list_jobs": ("read", "list_jobs"),
        "get_job": ("read", "get_job"),
        "pause_job": ("write", "pause_job"),
        "resume_job": ("write", "resume_job"),
        "delete_job": ("destructive", "delete_job"),
        "update_job": ("destructive", "update_job"),
    }
    assert {e.method for e in CATALOG.values() if e.spec.unchecked} == {"update_job"}
    # The legacy callback-URL API is not supported.
    assert "create_job" not in {e.method for e in CATALOG.values()}


def test_a_transfer_timer_takes_the_transfer_tools_arguments():
    transfer = load_catalog(["transfer"])[
        T.replace("TimersClient", "TransferClient") + "submit_transfer"
    ]
    timer = CATALOG[T + "create_transfer_timer"]
    assert set(transfer.spec.params) <= set(timer.spec.params)
    for name, p in transfer.spec.params.items():
        assert timer.spec.params[name] == p, name  # same types, paths and path markers


# -- schedules ---------------------------------------------------------------------------


def test_run_once():
    assert dict(schedule(run_at="2030-01-01T00:00:00Z")) == {
        "type": "once",
        "datetime": "2030-01-01T00:00:00Z",
    }


def test_repeating_with_each_kind_of_end():
    runs = schedule(interval_seconds=3600, end_after_runs=5)
    assert runs["type"] == "recurring" and runs["interval_seconds"] == 3600
    assert runs["end"] == {"condition": "iterations", "iterations": 5}
    until = schedule(
        interval_seconds=60, start="2030-01-01T00:00:00Z", end_at="2031-01-01T00:00:00Z"
    )
    assert until["end"] == {"condition": "time", "datetime": "2031-01-01T00:00:00Z"}
    assert until["start"] == "2030-01-01T00:00:00Z"


def test_a_repeating_timer_may_have_no_end():
    assert schedule(interval_seconds=3600)["end"] is globus_sdk.MISSING


@pytest.mark.parametrize(
    "kwargs",
    [
        {},
        {"run_at": "2030-01-01T00:00:00Z", "interval_seconds": 60},
        {"run_at": "2030-01-01T00:00:00Z", "end_after_runs": 2},
        {"interval_seconds": 60, "end_after_runs": 2, "end_at": "2031-01-01T00:00:00Z"},
    ],
)
def test_contradictory_schedules_are_rejected(kwargs):
    with pytest.raises(ToolError):
        schedule(**kwargs)


def test_the_two_timer_kinds_are_built_from_their_arguments():
    t = transfer_timer(
        name="n",
        interval_seconds=600,
        source_endpoint="s",
        destination_endpoint="d",
        DATA=[{"source_path": "/a", "destination_path": "/b"}],
    )["timer"]
    assert t["timer_type"] == "transfer" and t["schedule"]["interval_seconds"] == 600
    assert t["body"]["DATA"][0]["source_path"] == "/a"
    f = flow_timer(FLOW, {"x": 1}, name="n", run_at="2030-01-01T00:00:00Z")["timer"]
    assert f["timer_type"] == "flow" and f["flow_id"] == FLOW and f["body"] == {"x": 1}


# -- through the server -------------------------------------------------------------------


@pytest.fixture
def sdk(monkeypatch: pytest.MonkeyPatch) -> Mock:
    client = Mock()
    client.create_timer.return_value = Mock(data={"timer": {"job_id": "j1"}})
    client.update_job.return_value = Mock(data={"job_id": "j1"})
    client.delete_job.return_value = Mock(data={"deleted": True})
    client.list_jobs.return_value = Mock(
        data={"jobs": [{"job_id": "j1", "name": "n", "callback_body": {"x": 1}}]}
    )
    monkeypatch.setattr("globus_sdk_mcp.core.get_client", lambda ctx, cls, **init: client)
    monkeypatch.setattr("globus_sdk_mcp.context.get_globus_app", lambda: Mock())
    return client


def connect(**config: Any) -> Client:
    warden = Warden(WardenConfig.model_validate(config))
    return Client(create_server(["timers"], Policy(), warden), mode="legacy")


def refused(result: Any) -> bool:
    return result.is_error and "refused" in result.content[0].text


def call(level: str, method: str, **arguments: Any) -> tuple[str, dict[str, Any]]:
    return f"call_{level}_method", {"method": T + method, "arguments": arguments}


def transfer_timer_call(src="/data/a", dst="/in/a", **extra: Any):
    return call(
        "write",
        "create_transfer_timer",
        source_endpoint="c1",
        destination_endpoint="c2",
        DATA=[{"source_path": src, "destination_path": dst}],
        interval_seconds=3600,
        **extra,
    )


PATHS = {
    "resources": [
        {"collection": "c1", "read": ["/data/"]},
        {"collection": "c2", "write": ["/in/"]},
    ]
}


@pytest.mark.anyio
async def test_a_transfer_timer_is_created_with_one_call_to_create_timer(sdk):
    async with connect() as c:
        result = await c.call_tool(*transfer_timer_call(name="nightly", end_after_runs=3))
    assert not result.is_error
    timer = sdk.create_timer.call_args.kwargs["timer"]
    assert timer["timer_type"] == "transfer" and timer["name"] == "nightly"
    assert timer["schedule"]["end"]["iterations"] == 3


@pytest.mark.anyio
async def test_a_transfer_timer_follows_the_path_rules(sdk):
    async with connect(**PATHS) as c:
        assert not (await c.call_tool(*transfer_timer_call())).is_error
        assert refused(await c.call_tool(*transfer_timer_call(src="/secret/a")))
        assert refused(await c.call_tool(*transfer_timer_call(dst="/elsewhere/a")))
    assert sdk.create_timer.call_count == 1


@pytest.mark.anyio
async def test_a_flow_timer_follows_the_flow_rules(sdk):
    def flow(flow_id: str):
        return call(
            "write",
            "create_flow_timer",
            flow_id=flow_id,
            body={"x": 1},
            run_at="2030-01-01T00:00:00Z",
        )

    async with connect(resources=[{"flow": FLOW}]) as c:
        assert not (await c.call_tool(*flow(FLOW))).is_error
        assert refused(await c.call_tool(*flow(OTHER_FLOW)))
    assert sdk.create_timer.call_count == 1


@pytest.mark.anyio
async def test_an_unchecked_update_runs_without_resources_and_is_refused_with_them(sdk):
    update = call("destructive", "update_job", job_id="j1", data={"name": "x"})
    async with connect() as c:
        assert not (await c.call_tool(*update)).is_error
    for config in (PATHS, {"resources": []}, {"resources": [{"flow": "any"}]}):
        async with connect(**config) as c:
            denied = await c.call_tool(*update)
            assert refused(denied) and "can't be checked" in denied.content[0].text, config
    assert sdk.update_job.call_count == 1


@pytest.mark.anyio
async def test_listing_pausing_and_deleting_are_not_gated(sdk):
    sdk.pause_job.return_value = Mock(data={})
    async with connect(**PATHS) as c:
        listing = await c.call_tool(*call("read", "list_jobs"))
        assert not listing.is_error and "callback_body" not in listing.content[0].text
        assert not (await c.call_tool(*call("write", "pause_job", job_id="j1"))).is_error
        assert not (await c.call_tool(*call("destructive", "delete_job", job_id="j1"))).is_error


@pytest.mark.anyio
async def test_max_access_write_leaves_no_way_to_delete_or_update(sdk):
    server = create_server(["timers"], Policy(max_access="write"), Warden())
    async with Client(server, mode="legacy") as c:
        result = await c.call_tool(*call("destructive", "update_job", job_id="j", data={}))
    assert result.is_error
