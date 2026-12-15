"""Path rules on the Globus server: which directories of which collections may be touched."""

from typing import Any
from unittest.mock import Mock

import pytest
from globus_aps_mcp_warden import Warden, WardenConfig, load_config
from mcp.client import Client

from globus_sdk_mcp.catalog import load_catalog, validate_tool
from globus_sdk_mcp.policy import Policy
from globus_sdk_mcp.resolver import catalog_resolver
from globus_sdk_mcp.server import create_server
from globus_sdk_mcp.spec import ParamSpec

P = "globus_sdk.TransferClient."
RULES = {
    "resources": [
        {"collection": "c1", "read": ["/data/"], "write": ["/out/"]},
        {"collection": "c2", "write": ["/in/"]},
    ]
}


class Sink:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def emit(self, event: dict[str, Any]) -> None:
        self.events.append(event)


@pytest.fixture
def sdk(monkeypatch: pytest.MonkeyPatch) -> Mock:
    client = Mock()
    client.operation_ls.return_value = Mock(data={"path": "/", "DATA": []})
    client.operation_mkdir.return_value = Mock(data={"code": "DirectoryCreated"})
    client.submit_transfer.return_value = Mock(data={"task_id": "t1"})
    client.submit_delete.return_value = Mock(data={"task_id": "t2"})
    monkeypatch.setattr("globus_sdk_mcp.core.get_client", lambda ctx, cls: client)
    monkeypatch.setattr("globus_sdk_mcp.context.get_globus_app", lambda: Mock())
    return client


def connect(sink: Sink | None = None, **config: Any) -> Client:
    warden = Warden(WardenConfig.model_validate(config), sink=sink)
    return Client(create_server(["transfer"], Policy(), warden), mode="legacy")


def transfer(src: str, dst: str, source="c1", destination="c2") -> dict[str, Any]:
    return {
        "source_endpoint": source,
        "destination_endpoint": destination,
        "DATA": [{"source_path": src, "destination_path": dst}],
    }


def delete(*paths: str, **extended: Any) -> dict[str, Any]:
    args: dict[str, Any] = {
        "method": P + "submit_delete",
        "arguments": {"endpoint": "c1", "DATA": [{"path": p} for p in paths]},
    }
    if extended:
        args["arguments"]["mcp_options"] = {"extended_params": extended}
    return args


def refused(result: Any) -> bool:
    return result.is_error and "refused" in result.content[0].text


@pytest.mark.anyio
async def test_listing_is_a_read_of_one_collection(sdk):
    async with connect(**RULES) as c:
        assert not (
            await c.call_tool(P + "operation_ls", {"endpoint_id": "c1", "path": "/data/x"})
        ).is_error
        for endpoint, path in (
            ("c1", "/out/"),
            ("c1", "/data/../etc"),
            ("c2", "/data/"),
            ("c9", "/data/"),
        ):
            result = await c.call_tool(P + "operation_ls", {"endpoint_id": endpoint, "path": path})
            assert refused(result), (endpoint, path)
    assert sdk.operation_ls.call_count == 1


@pytest.mark.anyio
async def test_a_transfer_reads_the_source_and_writes_the_destination(sdk):
    async with connect(**RULES) as c:
        assert not (await c.call_tool(P + "submit_transfer", transfer("/data/a", "/in/a"))).is_error
        assert sdk.submit_transfer.call_count == 1
        for src, dst, source, destination in (
            ("/out/a", "/in/a", "c1", "c2"),  # c1 allows writing /out/, not reading it
            ("/data/a", "/elsewhere", "c1", "c2"),
            ("/data/a", "/out/a", "c2", "c1"),  # the collections the wrong way round
            ("/data/a", "/in/a", "c1", "c9"),  # a collection with no rules
        ):
            result = await c.call_tool(
                P + "submit_transfer", transfer(src, dst, source, destination)
            )
            assert refused(result), (src, dst, source, destination)
    assert sdk.submit_transfer.call_count == 1


@pytest.mark.anyio
async def test_every_item_of_a_multi_item_transfer_is_checked(sdk):
    args = transfer("/data/a", "/in/a")
    args["DATA"].append({"source_path": "/data/b", "destination_path": "/oops/b"})
    async with connect(**RULES) as c:
        assert refused(await c.call_tool(P + "submit_transfer", args))
    assert sdk.submit_transfer.call_count == 0


@pytest.mark.anyio
async def test_a_delete_is_a_write_and_works_through_the_deferred_tool(sdk):
    async with connect(**RULES) as c:
        assert refused(await c.call_tool("call_destructive_method", delete("/out/a", "/data/b")))
        assert refused(await c.call_tool("call_destructive_method", delete("/out/a", "/out/../x")))
        assert sdk.submit_delete.call_count == 0
        assert not (
            await c.call_tool("call_destructive_method", delete("/out/a", "/out/b/"))
        ).is_error
    assert sdk.submit_delete.call_count == 1


@pytest.mark.anyio
async def test_wildcards_cannot_be_checked_so_they_are_refused(sdk):
    async with connect(**RULES) as c:
        result = await c.call_tool(
            "call_destructive_method", delete("/out/*", interpret_globs=True)
        )
        assert refused(result) and "wildcard" in result.content[0].text
        # Without interpret_globs a '*' is just part of a name.
        assert not (await c.call_tool("call_destructive_method", delete("/out/*"))).is_error


@pytest.mark.anyio
async def test_mkdir_is_a_write(sdk):
    async with connect(**RULES) as c:
        make = lambda path: c.call_tool(  # noqa: E731
            "call_write_method",
            {"method": P + "operation_mkdir", "arguments": {"endpoint_id": "c1", "path": path}},
        )
        assert refused(await make("/data/new"))
        assert not (await make("/out/new")).is_error


@pytest.mark.anyio
async def test_refusals_are_audited_with_the_rule(sdk):
    sink = Sink()
    async with connect(sink, audit={}, **RULES) as c:
        await c.call_tool(P + "operation_ls", {"endpoint_id": "c1", "path": "/etc"})
    (event,) = [e for e in sink.events if e["event"] == "decision"]
    assert event["outcome"] == "denied" and event["rule"] == "resources[0].read"


@pytest.mark.anyio
async def test_the_model_is_told_that_paths_are_limited(sdk):
    async with connect(**RULES) as c:
        assert "particular directories" in c.instructions


@pytest.mark.anyio
async def test_without_path_rules_nothing_is_checked(sdk):
    for config in ({}, {"max_access": "destructive"}, {"audit": {}}):
        async with connect(**config) as c:
            assert not (
                await c.call_tool(P + "operation_ls", {"endpoint_id": "x", "path": "/etc"})
            ).is_error
            assert not (await c.call_tool("call_destructive_method", delete("/anything"))).is_error


@pytest.mark.anyio
async def test_a_read_only_server_needs_no_path_rules(sdk):
    async with connect(max_access="read") as c:
        names = {t.name for t in (await c.list_tools()).tools}
        assert P + "operation_ls" in names and P + "submit_transfer" not in names
        assert not (
            await c.call_tool(P + "operation_ls", {"endpoint_id": "x", "path": "/etc"})
        ).is_error


# -- what the resolver reports and what the catalog insists on -------------------------------


@pytest.mark.anyio
async def test_the_resolver_lists_every_path_with_its_collection_and_use():
    resolve = catalog_resolver(load_catalog(["transfer"]))
    call = await resolve(P + "submit_transfer", transfer("/a", "/b"))
    assert call is not None
    assert [(r.collection, r.path, r.access) for r in call.resources] == [
        ("c1", "/a", "read"),
        ("c2", "/b", "write"),
    ]
    reported = await resolve(P + "get_task", {"task_id": "t"})
    assert reported is not None and reported.resources == ()


@pytest.mark.anyio
@pytest.mark.parametrize(
    "arguments",
    [
        {"endpoint": "c1", "DATA": "/out/a"},  # not a list
        {"endpoint": "c1", "DATA": ["/out/a"]},  # not objects
        {"endpoint": "c1", "DATA": [{"path": 7}]},
        {"DATA": [{"path": "/out/a"}]},  # no collection to judge it against
    ],
)
async def test_arguments_that_cannot_be_read_are_refused_not_skipped(arguments):
    resolve = catalog_resolver(load_catalog(["transfer"]))
    call = await resolve(
        "call_destructive_method", {"method": P + "submit_delete", "arguments": arguments}
    )
    assert call is not None and call.resources
    assert (
        Warden(WardenConfig.model_validate(RULES))._resource_problem(call.resources[0]) is not None
    )


def test_every_path_parameter_in_the_catalog_declares_how_it_is_used():
    for entry in load_catalog().values():
        validate_tool(
            entry.client_cls, entry.method, entry.spec, entry.client_args
        )  # raises if one does not


def test_a_new_path_parameter_without_a_declaration_fails_at_startup():
    entry = next(e for e in load_catalog(["transfer"]).values() if e.method == "operation_mkdir")
    bare = ParamSpec(type="string", description="x", required=True)
    tool = entry.spec.model_copy(update={"params": {**entry.spec.params, "path": bare}})
    with pytest.raises(ValueError, match="needs a 'resource' declaration"):
        validate_tool(entry.client_cls, entry.method, tool)


def test_a_resource_must_point_at_a_real_collection_parameter():
    entry = next(e for e in load_catalog(["transfer"]).values() if e.method == "operation_mkdir")
    path = entry.spec.params["path"]
    assert path.resource is not None
    wrong = path.model_copy(
        update={"resource": path.resource.model_copy(update={"collection": "nope"})}
    )
    tool = entry.spec.model_copy(update={"params": {**entry.spec.params, "path": wrong}})
    with pytest.raises(ValueError, match="top-level string parameter"):
        validate_tool(entry.client_cls, entry.method, tool)


# -- the tutorial example -------------------------------------------------------------------

TUTORIAL_1 = "6c54cade-bde5-45c1-bdea-f4bd71dba2cc"
TUTORIAL_2 = "31ce9ba0-176d-45a5-add3-f37d233ba47d"


@pytest.mark.anyio
async def test_the_tutorial_transfer_example_does_what_it_says(sdk):
    config = load_config("warden.tutorial-transfer.example.yaml")
    config.audit = None
    async with Client(create_server(["transfer"], Policy(), Warden(config)), mode="legacy") as c:
        names = {t.name.removeprefix(P) for t in (await c.list_tools()).tools}
        assert names == {
            "operation_ls",
            "submit_transfer",
            "get_task",
            "task_list",
            "task_event_list",
        }

        def move(src: str, dst: str, source=TUTORIAL_1, destination=TUTORIAL_2):
            return c.call_tool(P + "submit_transfer", transfer(src, dst, source, destination))

        for src, dst in (
            ("/share/godata/file1.txt", "/~/mcp_testing/file1.txt"),
            ("/~/a", "/~/mcp_testing/"),
        ):
            assert not (await move(src, dst)).is_error, (src, dst)
        for src, dst, source, destination in (
            ("/share/godata/file1.txt", "/~/other/file1.txt", TUTORIAL_1, TUTORIAL_2),
            ("/share/godata/file1.txt", "/~/mcp_testing/../x", TUTORIAL_1, TUTORIAL_2),
            ("/share/godata/file1.txt", "/home/me/mcp_testing/x", TUTORIAL_1, TUTORIAL_2),
            ("/etc/passwd", "/~/mcp_testing/x", TUTORIAL_1, TUTORIAL_2),
            ("/~/mcp_testing/a", "/share/x", TUTORIAL_2, TUTORIAL_1),  # the wrong direction
            ("/share/godata/file1.txt", "/~/mcp_testing/x", TUTORIAL_1, "someone-else"),
        ):
            assert refused(await move(src, dst, source, destination)), (src, dst, source)
        assert sdk.submit_transfer.call_count == 2

        ls = lambda endpoint, path: c.call_tool(  # noqa: E731
            P + "operation_ls", {"endpoint_id": endpoint, "path": path}
        )
        assert not (await ls(TUTORIAL_1, "/share/godata/")).is_error
        assert refused(await ls(TUTORIAL_2, "/~/mcp_testing/"))  # write-only, so not listable
