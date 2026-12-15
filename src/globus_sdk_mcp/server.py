import argparse
import sys
from collections.abc import Iterable
from importlib.metadata import version as _get_distribution_version
from pathlib import Path

from globus_aps_mcp_warden import Warden, WardenExtension, load_config
from mcp.server.mcpserver import MCPServer

from globus_sdk_mcp.adapters import register_direct
from globus_sdk_mcp.catalog import available_services, load_catalog
from globus_sdk_mcp.context import lifespan
from globus_sdk_mcp.meta import DESCRIBE_TOOL, LIST_TOOL, register_meta
from globus_sdk_mcp.policy import Policy
from globus_sdk_mcp.resolver import catalog_resolver
from globus_sdk_mcp.spec import ACCESS_LEVELS

DEFAULT_SERVICES = ("auth", "transfer", "search", "flows", "compute")

SERVER_INSTRUCTIONS = """\
Use the Globus data platform to move and discover scientific datasets.

NOTE: Globus Transfer collections may sometimes be referred to as "endpoints", "shares", \
or "shared endpoints" for historical reasons."""

DEFERRED_NOTE = """

Additional methods are available through list_methods, describe_method and the \
call_<access>_method tools. List them first, then describe the one you need."""


RESTRICTED_NOTE = """

This server only permits methods up to '{level}' access. Other methods are intentionally \
unavailable; they cannot be found or enabled from here."""


HIDDEN_NOTE = """

Some methods are intentionally unavailable on this server; they cannot be found or enabled \
from here."""


def create_server(
    services: Iterable[str], policy: Policy | None = None, warden: Warden | None = None
) -> MCPServer:
    policy = policy or Policy()
    warden = warden or Warden()
    catalog = {
        k: e
        for k, e in policy.apply(load_catalog(services)).items()
        if warden.visible(e.id, e.spec.access)
    }
    restricted = policy.max_access != "destructive"
    has_deferred = any(e.spec.expose == "deferred" for e in catalog.values())
    if has_deferred and not all(warden.visible(t, "read") for t in (LIST_TOOL, DESCRIBE_TOOL)):
        print(
            f"warning: some permitted methods are only reachable through {LIST_TOOL} and"
            f" {DESCRIBE_TOOL}, but the warden does not permit those tools, so a model cannot"
            " discover them. Add them to 'allow' or remove the restriction.",
            file=sys.stderr,
        )
    mcp = MCPServer(
        "Globus SDK MCP",
        lifespan=lifespan,
        version=_get_distribution_version("globus-sdk-mcp"),
        extensions=[WardenExtension(warden, catalog_resolver(catalog))] if warden.active else [],
        instructions=(
            SERVER_INSTRUCTIONS
            + (DEFERRED_NOTE if has_deferred else "")
            + (RESTRICTED_NOTE.format(level=policy.max_access) if restricted else "")
            + (HIDDEN_NOTE if warden.hides_tools and not restricted else "")
            + (f"\n\n{warden.notice()}" if warden.notice() else "")
        ),
    )
    register_direct(mcp, catalog)
    register_meta(mcp, catalog, policy.max_access)
    return mcp


def select_services(requested: Iterable[str] | None) -> list[str]:
    """The services to load: the defaults if none are requested, every service for "all"."""
    available = available_services()
    names = list(requested or DEFAULT_SERVICES)
    if "all" in names:
        return available
    unknown = sorted(set(names) - set(available))
    if unknown:
        raise ValueError(
            f"Unknown service(s): {', '.join(unknown)}. Available: {', '.join(available)}"
        )
    return list(dict.fromkeys(names))


def parse_arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Globus SDK MCP Server")
    parser.add_argument(
        "--services",
        nargs="+",
        metavar="SERVICE",
        help=(
            f"Services to load, or 'all'. Available: {', '.join(available_services())}."
            f" Defaults to: {' '.join(DEFAULT_SERVICES)}."
        ),
    )
    parser.add_argument(
        "--max-access",
        choices=ACCESS_LEVELS,
        default=Policy().max_access,
        help=(
            "Highest access level to expose: read, write, or destructive. Tools above it are"
            " not registered at all. Defaults to destructive (no restriction)."
        ),
    )
    parser.add_argument(
        "--warden",
        type=Path,
        metavar="FILE",
        help="YAML file of deny rules, rate limits, approval rules and audit settings.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_arguments()
    warden = Warden(load_config(args.warden) if args.warden else None)
    # The config file may set its own ceiling; the stricter of the two applies.
    ceiling = warden.config.max_access or "destructive"
    level = min(args.max_access, ceiling, key=ACCESS_LEVELS.index)
    try:
        services = select_services(args.services)
    except ValueError as err:
        sys.exit(f"error: {err}")
    create_server(services, Policy(max_access=level), warden).run(transport="stdio")


if __name__ == "__main__":
    main()
