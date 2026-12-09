import pytest

from globus_sdk_mcp.catalog import load_catalog
from globus_sdk_mcp.policy import Policy
from globus_sdk_mcp.server import create_server

PREFIX = "globus_sdk.TransferClient."


async def names(**kw) -> set[str]:
    return {t.name for t in await create_server(["transfer"], Policy(**kw)).list_tools()}


@pytest.mark.anyio
async def test_read_only_hides_write_and_destructive_everywhere():
    tools = await names(max_access="read")
    assert PREFIX + "submit_transfer" not in tools  # a direct write tool
    assert {"call_write_method", "call_destructive_method"}.isdisjoint(tools)
    assert {"call_read_method", "search_methods", PREFIX + "get_task"} <= tools


@pytest.mark.anyio
async def test_write_level_keeps_write_but_not_destructive():
    tools = await names(max_access="write")
    assert PREFIX + "submit_transfer" in tools and "call_write_method" in tools
    assert "call_destructive_method" not in tools


@pytest.mark.anyio
async def test_default_policy_restricts_nothing():
    assert len(await names()) == 11


def test_filtered_methods_cannot_be_searched_or_described():
    catalog = Policy(max_access="read").apply(load_catalog(["transfer"]))
    assert PREFIX + "submit_delete" not in catalog and PREFIX + "get_endpoint" in catalog
