"""Builders for Timers methods: a timer is a transfer or flow run, plus a schedule."""

from typing import Any

import globus_sdk
from mcp.server.mcpserver.exceptions import ToolError

from globus_sdk_mcp.services.transfer.builders import transfer_data

_MISSING = globus_sdk.MISSING


def schedule(
    run_at: str | None = None,
    interval_seconds: int | None = None,
    start: str | None = None,
    end_after_runs: int | None = None,
    end_at: str | None = None,
) -> globus_sdk.OnceTimerSchedule | globus_sdk.RecurringTimerSchedule:
    """Run once at `run_at`, or repeat every `interval_seconds` (optionally from `start`, and
    until a number of runs or a time). Exactly one of the two must be given."""
    if (run_at is None) == (interval_seconds is None):
        raise ToolError("Give either run_at (run once) or interval_seconds (repeat), not both.")
    if run_at is not None:
        if start or end_after_runs or end_at:
            raise ToolError("start, end_after_runs and end_at are only for repeating timers.")
        return globus_sdk.OnceTimerSchedule(run_at)
    if end_after_runs is not None and end_at is not None:
        raise ToolError("Give end_after_runs or end_at, not both.")
    end: Any = _MISSING
    if end_after_runs is not None:
        end = {"condition": "iterations", "iterations": end_after_runs}
    elif end_at is not None:
        end = {"condition": "time", "datetime": end_at}
    assert interval_seconds is not None
    return globus_sdk.RecurringTimerSchedule(
        interval_seconds, start=start if start else _MISSING, end=end
    )


def transfer_timer(
    name: str | None = None,
    run_at: str | None = None,
    interval_seconds: int | None = None,
    start: str | None = None,
    end_after_runs: int | None = None,
    end_at: str | None = None,
    **transfer: Any,
) -> dict[str, Any]:
    """A timer that runs a transfer (the same fields as submit_transfer) on a schedule."""
    timer = globus_sdk.TransferTimer(
        name=name if name else _MISSING,
        schedule=schedule(run_at, interval_seconds, start, end_after_runs, end_at),
        body=transfer_data(**transfer)["data"],
    )
    return {"timer": timer}


def flow_timer(
    flow_id: str,
    body: dict[str, Any],
    name: str | None = None,
    run_at: str | None = None,
    interval_seconds: int | None = None,
    start: str | None = None,
    end_after_runs: int | None = None,
    end_at: str | None = None,
) -> dict[str, Any]:
    """A timer that runs a flow, with `body` as its input, on a schedule."""
    timer = globus_sdk.FlowTimer(
        flow_id=flow_id,
        name=name if name else _MISSING,
        schedule=schedule(run_at, interval_seconds, start, end_after_runs, end_at),
        body=body,
    )
    return {"timer": timer}
