import pytest


def test_default_services_are_the_common_ones():
    from globus_sdk_mcp.server import DEFAULT_SERVICES, select_services

    assert select_services(None) == list(DEFAULT_SERVICES)
    assert set(DEFAULT_SERVICES) == {"auth", "transfer", "search", "flows", "compute"}


def test_services_can_be_chosen_or_all():
    from globus_sdk_mcp.catalog import available_services
    from globus_sdk_mcp.server import select_services

    assert select_services(["gcs", "transfer", "gcs"]) == ["gcs", "transfer"]
    assert select_services(["all"]) == available_services()
    with pytest.raises(ValueError, match="Unknown service.*nope.*Available"):
        select_services(["transfer", "nope"])


def warden_with(**config):
    from globus_aps_mcp_warden import Warden, WardenConfig

    return Warden(WardenConfig.model_validate(config))


def test_a_warden_allow_list_picks_the_services_when_none_are_given():
    from globus_sdk_mcp.server import select_services

    allow = {"allow": [{"tools": ["globus_sdk.TimersClient.list_jobs", "globus_sdk.GCSClient.*"]}]}
    assert select_services(None, warden_with(**allow)) == ["gcs", "timers"]
    by_level = {"allow": [{"access": ["destructive"], "tools": ["globus_sdk.Groups*"]}]}
    assert select_services(None, warden_with(**by_level)) == ["groups"]
    assert select_services(None, warden_with(allow=[])) == []


def test_without_an_allow_list_the_defaults_load_even_with_a_warden():
    from globus_sdk_mcp.server import DEFAULT_SERVICES, select_services

    only_audit = warden_with(rate_limits=[{"tools": ["*"], "limit": 5, "per": 60}])
    assert select_services(None, only_audit) == list(DEFAULT_SERVICES)


def test_services_and_an_allow_list_cannot_be_combined():
    from globus_sdk_mcp.server import select_services

    allow = warden_with(allow=[{"tools": ["globus_sdk.TimersClient.list_jobs"]}])
    with pytest.raises(ValueError, match="can't be combined with a warden 'allow' list"):
        select_services(["transfer"], allow)
    # A warden without an allow list is fine: --services is then the only thing choosing methods.
    only_limits = warden_with(rate_limits=[{"tools": ["*"], "limit": 5, "per": 60}])
    assert select_services(["transfer"], only_limits) == ["transfer"]


def test_an_allow_list_naming_methods_above_the_ceiling_or_unknown_methods_is_an_error():
    from globus_sdk_mcp.server import check_allow_list

    delete = "globus_sdk.TransferClient.submit_delete"
    read = "globus_sdk.TransferClient.get_task"
    check_allow_list(warden_with(allow=[{"tools": [read, delete]}]), "destructive")
    with pytest.raises(
        ValueError, match=r"above --max-access 'read'.*submit_delete \(destructive\)"
    ):
        check_allow_list(warden_with(allow=[{"tools": [read, delete]}]), "read")
    with pytest.raises(ValueError, match="don't exist: globus_sdk.TransferClient.no_such"):
        check_allow_list(
            warden_with(allow=[{"tools": ["globus_sdk.TransferClient.no_such"]}]), "write"
        )


def test_the_allow_list_check_skips_globs_meta_tools_and_missing_lists():
    from globus_sdk_mcp.server import check_allow_list

    globs = warden_with(
        allow=[{"tools": ["list_methods", "describe_method", "globus_sdk.*.delete_*"]}]
    )
    check_allow_list(globs, "read")
    check_allow_list(warden_with(), "read")  # no allow list: nothing to check
    check_allow_list(warden_with(allow=[]), "read")


def test_show_permissions_lists_methods_and_the_resources_that_apply(capsys, monkeypatch):
    import sys

    from globus_sdk_mcp import server

    cfg = {
        "allow": [{"tools": ["globus_sdk.TransferClient.submit_transfer"]}],
        "require_approval": [{"access": ["write"]}],
        "resources": [{"collection": "6c54cade-bde5-45c1-bdea-f4bd71dba2cc", "read": ["/a/"]}],
    }
    monkeypatch.setattr(
        server,
        "load_config",
        lambda path: __import__("globus_aps_mcp_warden").WardenConfig.model_validate(cfg),
    )
    monkeypatch.setattr(sys, "argv", ["x", "--warden", "w.yaml", "--show-permissions"])
    monkeypatch.setattr(
        server, "create_server", lambda *a, **k: pytest.fail("must not start the server")
    )
    server.main()
    out = capsys.readouterr().out
    assert "globus_sdk.TransferClient.submit_transfer" in out
    assert "approval required (require_approval[0])" in out
    assert "collections, read: 6c54cade-bde5-45c1-bdea-f4bd71dba2cc: /a/" in out
    assert "collections, write: none permitted" in out
    assert "operation_ls" not in out


def test_show_permissions_uses_resource_names(capsys, monkeypatch):
    import sys

    from globus_aps_mcp_warden import WardenConfig

    from globus_sdk_mcp import server

    cfg = {
        "allow": [{"tools": ["globus_sdk.TransferClient.operation_ls"]}],
        "resources": [
            {
                "name": "Tutorial 1",
                "collection": "6c54cade-bde5-45c1-bdea-f4bd71dba2cc",
                "read": ["/a/"],
            }
        ],
    }
    monkeypatch.setattr(server, "load_config", lambda path: WardenConfig.model_validate(cfg))
    monkeypatch.setattr(sys, "argv", ["x", "--warden", "w.yaml", "--show-permissions"])
    server.main()
    out = capsys.readouterr().out
    assert "Tutorial 1 (6c54cade-bde5-45c1-bdea-f4bd71dba2cc): /a/" in out
    assert "[0] collection: Tutorial 1 (6c54cade" in out
