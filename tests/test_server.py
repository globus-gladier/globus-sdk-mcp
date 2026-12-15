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
