import argparse
import os
import sys
from collections.abc import Iterable
from importlib.metadata import version as _get_distribution_version
from pathlib import Path

from globus_aps_mcp_warden import Warden, WardenExtension, load_config
from mcp.server.mcpserver import MCPServer

from globus_sdk_mcp.adapters import register_direct
from globus_sdk_mcp.catalog import CatalogEntry, available_services, load_catalog
from globus_sdk_mcp.context import lifespan
from globus_sdk_mcp.http import TOKENS_ENV_VAR, load_tokens
from globus_sdk_mcp.http import serve as serve_http
from globus_sdk_mcp.meta import DESCRIBE_TOOL, LIST_TOOL, register_meta
from globus_sdk_mcp.permissions_report import permissions_report
from globus_sdk_mcp.policy import Policy
from globus_sdk_mcp.resolver import catalog_resolver
from globus_sdk_mcp.spec import ACCESS_LEVELS

TRANSPORTS = ("stdio", "http")
DEFAULT_HOST, DEFAULT_PORT, DEFAULT_PATH = "127.0.0.1", 8000, "/mcp"
DEFAULT_SERVICES = ("auth", "transfer", "search", "flows", "compute")

SERVER_INSTRUCTIONS = """\
Use the Globus data platform to move and discover scientific datasets.

NOTE: Globus Transfer collections may sometimes be referred to as "endpoints", "shares", \
or "shared endpoints" for historical reasons. In a collection path, /~/ is the user's home \
directory."""

DEFERRED_NOTE = """

Additional methods are available through list_methods, describe_method and the \
call_<access>_method tools. List them first, then describe the one you need."""


RESTRICTED_NOTE = """

This server only permits methods up to '{level}' access. Other methods are intentionally \
unavailable; they cannot be found or enabled from here."""


HIDDEN_NOTE = """

Some methods are intentionally unavailable on this server; they cannot be found or enabled \
from here."""


def visible_catalog(
    services: Iterable[str], policy: Policy, warden: Warden
) -> dict[str, CatalogEntry]:
    """The methods the server offers: the services' methods that policy and warden both permit."""
    return {
        k: e
        for k, e in policy.apply(load_catalog(services)).items()
        if warden.visible(e.id, e.spec.access)
    }


def create_server(
    services: Iterable[str], policy: Policy | None = None, warden: Warden | None = None
) -> MCPServer:
    policy = policy or Policy()
    warden = warden or Warden()
    catalog = visible_catalog(services, policy, warden)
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


def select_services(requested: Iterable[str] | None, warden: Warden | None = None) -> list[str]:
    """The services to load.

    - `--services`: exactly those ("all" for every service). It can't be combined with a warden
      `allow` list, which chooses the services itself.
    - a warden `allow` list: every service that has a method it allows.
    - otherwise: the defaults.
    """
    available = available_services()
    allow = warden.config.allow if warden else None
    if requested:
        if allow is not None:
            raise ValueError("--services can't be combined with a warden 'allow' list.")
        names = list(requested)
        if "all" in names:
            return available
        unknown = sorted(set(names) - set(available))
        if unknown:
            raise ValueError(
                f"Unknown service(s): {', '.join(unknown)}. Available: {', '.join(available)}"
            )
        return list(dict.fromkeys(names))
    if allow is None:
        return list(DEFAULT_SERVICES)
    allowed = {
        e.service
        for e in load_catalog(available).values()
        if any(rule.matches(e.id, e.spec.access) for rule in allow)
    }
    return [name for name in available if name in allowed]


def check_allow_list(warden: Warden, ceiling: str) -> None:
    """Refuse an `allow` list that names methods that can't run: ones that don't exist, or ones
    above the access ceiling. Silently dropping them would hide a mistake. Globs are not checked."""
    allow = warden.config.allow
    if not allow:
        return
    known = {e.id: e.spec.access for e in load_catalog(available_services()).values()}
    unknown: set[str] = set()
    too_high: set[str] = set()
    for tool in (t for rule in allow for t in rule.tools):
        if any(c in tool for c in "*?[") or tool in (LIST_TOOL, DESCRIBE_TOOL):
            continue
        if tool not in known:
            unknown.add(tool)
        elif ACCESS_LEVELS.index(known[tool]) > ACCESS_LEVELS.index(ceiling):
            too_high.add(f"{tool} ({known[tool]})")
    problems = []
    if too_high:
        problems.append(
            f"the warden's allow list contains methods above --max-access '{ceiling}': "
            f"{', '.join(sorted(too_high))}. Remove them or raise --max-access"
        )
    if unknown:
        problems.append(
            "the warden's allow list contains methods that don't exist: "
            + ", ".join(sorted(unknown))
        )
    if problems:
        raise ValueError("; and ".join(problems) + ".")


def parse_arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Globus SDK MCP Server")
    parser.add_argument(
        "--services",
        nargs="+",
        metavar="SERVICE",
        help=(
            f"Services to load, or 'all'. Available: {', '.join(available_services())}."
            " Can't be used with a --warden file that has an 'allow' list, which chooses them."
            f" Without it: {' '.join(DEFAULT_SERVICES)}."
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
    parser.add_argument(
        "--show-permissions",
        action="store_true",
        help=(
            "Print the methods this configuration permits, with the approval, rate limit and"
            " resource rules that apply to each, then exit without starting the server."
        ),
    )
    parser.add_argument(
        "--transport",
        choices=TRANSPORTS,
        default="stdio",
        help=(
            "How clients connect: 'stdio' (the client starts this process; the default) or 'http'"
            " (streamable HTTP, one server for many clients). HTTP mode requires bearer tokens (see"
            " --tokens-file) unless you pass --no-auth."
        ),
    )
    parser.add_argument(
        "--host",
        help=f"HTTP only: address to listen on. Default {DEFAULT_HOST} (this machine only).",
    )
    parser.add_argument(
        "--port",
        type=int,
        help=f"HTTP only: port to listen on. Default {DEFAULT_PORT}.",
    )
    parser.add_argument(
        "--path",
        help=f"HTTP only: URL path of the endpoint. Default {DEFAULT_PATH}.",
    )
    parser.add_argument(
        "--tokens-file",
        type=Path,
        metavar="FILE",
        help=(
            "HTTP only: file of accepted bearer tokens, one per line (# comments allowed). Requests"
            " must then send 'Authorization: Bearer <token>'. Tokens can also be given in the"
            f" {TOKENS_ENV_VAR} environment variable, comma separated; both are combined."
        ),
    )
    parser.add_argument(
        "--no-auth",
        action="store_true",
        help=(
            "HTTP only: serve without requiring a bearer token, so whoever can reach the port acts"
            " with this server's Globus identity. Without this flag, HTTP mode refuses to start"
            " unless at least one token is configured."
        ),
    )
    args = parser.parse_args()
    http_only = {
        "--host": args.host,
        "--port": args.port,
        "--path": args.path,
        "--tokens-file": args.tokens_file,
        "--no-auth": args.no_auth or None,
    }
    if args.transport != "http" and (given := [f for f, v in http_only.items() if v is not None]):
        parser.error(f"{', '.join(given)} only work with --transport http")
    if args.port is not None and not 0 < args.port < 65536:
        parser.error("--port must be between 1 and 65535")
    if args.path is not None and not args.path.startswith("/"):
        parser.error("--path must start with '/'")
    return args


def is_local(host: str) -> bool:
    return host in ("localhost", "::1") or host.startswith("127.")


def main() -> None:
    args = parse_arguments()
    warden = Warden(load_config(args.warden) if args.warden else None)
    # The config file may set its own ceiling; the stricter of the two applies.
    ceiling = warden.config.max_access or "destructive"
    level = ACCESS_LEVELS[min(ACCESS_LEVELS.index(args.max_access), ACCESS_LEVELS.index(ceiling))]
    try:
        check_allow_list(warden, level)
        services = select_services(args.services, warden)
    except ValueError as err:
        sys.exit(f"error: {err}")
    policy = Policy(max_access=level)
    if args.show_permissions:
        catalog = visible_catalog(services, policy, warden)
        print(permissions_report(catalog, warden, level, services))
        return
    tokens: list[str] = []
    if args.transport == "http":
        try:
            tokens = load_tokens(args.tokens_file)
        except ValueError as err:
            sys.exit(f"error: {err}")
        if args.no_auth and tokens:
            sys.exit("error: --no-auth conflicts with the bearer tokens that are configured")
        if not tokens and not args.no_auth:
            sys.exit(
                "error: HTTP mode needs at least one bearer token: pass --tokens-file or set"
                f" {TOKENS_ENV_VAR} (comma separated), or pass --no-auth to serve without"
                " authentication."
            )
    elif os.environ.get(TOKENS_ENV_VAR):
        print(f"warning: {TOKENS_ENV_VAR} is ignored with --transport stdio.", file=sys.stderr)
    warden.record_session_start(
        config_file=args.warden,
        server=f"globus-sdk-mcp {_get_distribution_version('globus-sdk-mcp')}",
        services=services,
        access_ceiling=level,
        transport=args.transport,
        bearer_tokens_required=bool(tokens) if args.transport == "http" else None,
    )
    server = create_server(services, policy, warden)
    if args.transport == "stdio":
        server.run(transport="stdio")
        return
    host, port, path = (
        args.host or DEFAULT_HOST,
        args.port or DEFAULT_PORT,
        args.path or DEFAULT_PATH,
    )
    if not is_local(host):
        print(
            f"warning: listening on {host} with no authentication. Anyone who can reach this port"
            " can use this server's Globus identity, within what the warden allows."
            if not tokens
            else f"warning: listening on {host} over plain HTTP, so bearer tokens are sent"
            " unencrypted. Put TLS in front of it (a reverse proxy or tunnel).",
            file=sys.stderr,
        )
    print(
        f"serving MCP over HTTP at http://{host}:{port}{path}, "
        + (
            f"{len(tokens)} bearer token(s) accepted"
            if tokens
            else "authentication is OFF (--no-auth)"
        ),
        file=sys.stderr,
    )
    serve_http(server, host=host, port=port, path=path, tokens=tokens)


if __name__ == "__main__":
    main()
