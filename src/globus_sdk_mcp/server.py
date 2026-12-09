import argparse
from collections.abc import Iterable
from importlib.metadata import version as _get_distribution_version

from mcp.server.mcpserver import MCPServer

from globus_sdk_mcp.adapters import register_direct
from globus_sdk_mcp.catalog import available_services, load_catalog
from globus_sdk_mcp.context import lifespan
from globus_sdk_mcp.meta import register_meta
from globus_sdk_mcp.policy import Policy
from globus_sdk_mcp.spec import ACCESS_LEVELS

SERVER_INSTRUCTIONS = """\
Use the Globus data platform to move and discover scientific datasets.

NOTE: Globus Transfer collections may sometimes be referred to as "endpoints", "shares", \
or "shared endpoints" for historical reasons."""

DEFERRED_NOTE = """

Additional methods are available through search_methods, describe_method and the \
call_<access>_method tools. Search for the method you need first."""


def create_server(services: Iterable[str], policy: Policy | None = None) -> MCPServer:
    catalog = (policy or Policy()).apply(load_catalog(services))
    has_deferred = any(e.spec.expose == "deferred" for e in catalog.values())
    mcp = MCPServer(
        "Globus SDK MCP",
        lifespan=lifespan,
        version=_get_distribution_version("globus-sdk-mcp"),
        instructions=SERVER_INSTRUCTIONS + (DEFERRED_NOTE if has_deferred else ""),
    )
    register_direct(mcp, catalog)
    register_meta(mcp, catalog)
    return mcp


def parse_arguments() -> argparse.Namespace:
    services = available_services()
    parser = argparse.ArgumentParser(description="Globus SDK MCP Server")
    parser.add_argument(
        "--services",
        nargs="+",
        choices=services,
        default=services,
        metavar="SERVICE",
        help=f"Services to load tools for. Choices: {', '.join(services)}.",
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
    return parser.parse_args()


def main() -> None:
    args = parse_arguments()
    create_server(args.services, Policy(max_access=args.max_access)).run(transport="stdio")


if __name__ == "__main__":
    main()
