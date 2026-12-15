"""warden.full.example.yaml lists every method and resource rule; keep it valid and complete."""

import re
from pathlib import Path

import yaml
from globus_aps_mcp_warden import WardenConfig, load_config

from globus_sdk_mcp.catalog import available_services, load_catalog
from globus_sdk_mcp.meta import DESCRIBE_TOOL, LIST_TOOL

FILE = Path(__file__).parent.parent / "warden.full.example.yaml"


def test_it_loads_and_allows_exactly_the_tools_that_exist():
    config = load_config(FILE)
    listed = {t for rule in config.allow or [] for t in rule.tools}
    catalog = {e.id for e in load_catalog(available_services()).values()}
    assert listed == catalog | {LIST_TOOL, DESCRIBE_TOOL}
    assert config.resources is None  # as shipped, nothing is checked


def test_every_resource_rule_in_it_is_valid_once_uncommented():
    lines = FILE.read_text().splitlines()
    start = lines.index("# resources:")
    # Rules to uncomment start with '#' and three spaces; explanations have one space.
    uncommented = ["resources:"] + [
        line[2:] for line in lines[start + 1 :] if re.match(r"#   +\S", line)
    ]
    config = WardenConfig.model_validate(yaml.safe_load("\n".join(uncommented)))
    assert {r.kind for r in config.resources or []} == {
        "collection", "flow", "index", "compute_endpoint", "function", "group", "gcs_endpoint",
    }  # fmt: skip
