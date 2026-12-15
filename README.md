# globus-sdk-mcp

A highly experimental MCP server for more directly wrapping the Globus SDK Service methods, to be used as a general purpose MCP server, minimizing context usage, and with variable configurability to limit read/write and destructive behaviors as needed. Includes Warden bindings for adding access controls and auditing if desired.

Warden can be found here: https://github.com/globus-gladier/globus-aps-mcp-warden

## What it exposes

Currently exposes most Globus SDK methods:

- **Transfer:** everything but Endpoint Manager and Subscription
- **Flows:** flows methods, run methods
- **Search:** basic search + admin
- **Groups:** all current v2 groups ops
- **GCS:** full coverage
- **Timers:** full support, minus legacy calls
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

- **As yourself (default).** 
  - **Note:** this is untested. Use at your own risk.
- **As a client identity.** Set both env vars `GLOBUS_CLIENT_ID` and `GLOBUS_CLIENT_SECRET` to act as a Globus
  confidential client. It's best from a security perspective to run in this mode. I recommend relying on
  Globus service controls where possible.

## Run

```
# from a checkout of this repository:
uv run globus-sdk-mcp                           # default services, no restrictions, stdio transport
uv run globus-sdk-mcp --services transfer flows # only these services (or `all`)
uv run globus-sdk-mcp --max-access read         # read-only: write and destructive tools are not registered
uv run globus-sdk-mcp --warden warden.tutorial-transfer.example.yaml  # only what the config allows
```

`--max-access` and `--services` can be used together. If using Warden, provide `--max-access` in the
Warden file instead.

## Adding Limits to the MCP Server

You can limit the MCP server by access levels at a high level, or add very specific limits using Warden.
Both approaches are below. 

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

An example config is included: `warden.tutorial-transfer.example.yaml`.


### Context

Context depends on which services or methods you configure. By default, uses ~7K tokens
with default services and `--max-access read` Most methods are also `deferred`, such that
they are not automatically loaded into context. The downside is your LLM may need to
search for the methods it needs, but this is a nice easy middle-ground that provides
broad access to tools without adding additional context.

If you want to minimize your context, use Warden to restrict down to only individual methods
you want to use.