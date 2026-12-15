# globus-sdk-mcp

A highly experimental MCP server for more directly wrapping the Globus SDK Service methods, to be used as a general purpose MCP server, with variable configurability to limit read/write and destructive behaviors as desired. Includes Warden bindings for adding access controls and auditing if desired.

Warden can be found here: https://github.com/globus-gladier/globus-aps-mcp-warden

## What it exposes

Currently exposes the Globus SDK transfer, flows and search methods. Working on adding more!

- **Transfer:** search collections, list directories, submit transfers and deletes, and follow tasks.
- **Flows:** flows methods, run methods
- **Search:** basic search operations + admin
- **Groups:** list and inspect groups, create and update them, change their policies and membership, and delete them. Only the current (v2) Groups API is supported; the SDK has no legacy client.
- **Compute:** v3 compute methods
- **Auth:** Only basic stuff. Client, scope and project management is not exposed.

## Install

Requires [uv](https://docs.astral.sh/uv/).

For Claude Code, a read-only server:

```
claude mcp add globus -- uvx --from git+https://github.com/globus-gladier/globus-sdk-mcp.git globus-sdk-mcp --max-access read
```

For other clients, the same command in JSON:

```json
{
  "mcpServers": {
    "globus": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/globus-gladier/globus-sdk-mcp.git",
               "globus-sdk-mcp", "--warden", "/path/to/warden.yaml"],
      "env": {"GLOBUS_CLIENT_ID": "…", "GLOBUS_CLIENT_SECRET": "…"}
    }
  }
}
```

Omit `env` to log in as yourself. The flags after `globus-sdk-mcp` are described under
[Run](#run); the warden config files are in this repository (see
[Adding Limits](#adding-limits-to-the-mcp-server)), so download the one you want and pass its path.

## Auth

- **As yourself (default).** With no environment variables set, the server logs you in through the
  browser the first time a tool needs a token. The SDK caches the tokens, so later runs don't prompt.
  It uses a built-in public client id.
  - **Note:** this is untested. Use at your own risk.
- **As a client identity.** Set both `GLOBUS_CLIENT_ID` and `GLOBUS_CLIENT_SECRET` to act as a Globus
  confidential client. That is the better fit for unattended servers and for *pre-constrained
  credentials*, where the identity can only reach what you intend. Setting the secret without the id
  is an error. Setting only the id uses your own login with that client id.

The server can only do what that identity can do. Everything below narrows that further.

## Run

```
# from a checkout of this repository:
uv run globus-sdk-mcp                         # every tool, no restrictions, stdio transport
uv run globus-sdk-mcp --max-access read       # read-only: write and destructive tools are not registered
uv run globus-sdk-mcp --warden warden.tutorial-transfer.example.yaml  # only what the config allows
```

## Adding Limits to the MCP Server

You can limit the MCP server by access levels at a high level, or add very specific limits using Warden.

### Limit by Access Levels

Limiting by Access Levels is a very quick and dirty way to generally configure the MCP server for all
Globus SDK methods.

There are three access levels, each including the ones before it:

- `read`: methods that only read, like `globus_sdk.TransferClient.get_task` and `task_list`.
- `write`: methods that change data, like `globus_sdk.TransferClient.submit_transfer`.
- `destructive`: methods that delete resources, like `globus_sdk.TransferClient.submit_delete`.

`--max-access LEVEL` sets the highest level to expose. Tools above it are never registered, so they
can't be listed, described or called.

### Adding Limits with Warden

Warden gives you an audit log, rate-limits, an allow-deny list for specific methods, and some
payload restrictions for resources like specifying collection/paths.

An example config is included: `warden.tutorial-transfer.example.yaml` allows copying from Globus
Tutorial Collection 1 to Tutorial Collection 2. It reads `/share/` and `~/` on the first and may write
only `~/mcp_testing/` on the second. It also sets a rate limit and an audit log.
