from globus_aps_mcp_warden import DEFAULT_ACCESS_LEVELS

from globus_sdk_mcp.spec import ACCESS_LEVELS


def test_access_levels_match_the_wardens_vocabulary():
    # tools.yaml's read/write/destructive must mean the same thing to the warden that enforces them
    assert tuple(DEFAULT_ACCESS_LEVELS) == tuple(ACCESS_LEVELS)
