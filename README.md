# globus-sdk-mcp

A highly experimental MCP server for more directly wrapping the Globus SDK Service methods, to be used as a general purpose MCP server, minimizing context usage, and with variable configurability to limit read/write and destructive behaviors as needed. Includes Warden bindings for adding access controls and auditing if desired.

Run it wide open, in read-only mode, or lock it down to only transfer on a specific collection!

A TLDR is here: 

```yaml
allow:
  - tools:
      - globus_sdk.TransferClient.operation_ls
      - globus_sdk.TransferClient.submit_transfer
      - globus_sdk.TransferClient.get_task

max_access: write

resources:
  - collection: 6c54cade-bde5-45c1-bdea-f4bd71dba2cc
    name: "Tutorial Collection 1"
    read: ["/home/share/", "/~/"]
    write: ["/~/mcp_testing"]
```

Warden can be found here: https://github.com/globus-gladier/globus-aps-mcp-warden

## What it exposes

Currently exposes most Globus SDK methods:

- **Transfer:** everything but Endpoint Manager and Subscription
- **Flows:** Some support for reading/running/listing flows and runs
- **Search:**: full support
- **Groups:** v2 support, except subscription and identity-preference methods
- **GCS:** mostly supported minus Storage gateways and credential handling
- **Timers:** full support minus legacy
- **Compute:** full v3 support
- **Auth:** Only userinfo, identity lookup and identity providers.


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

- **As yourself** 
  - **Note:** this is untested. Use at your own risk.
- **As a client identity.** Set both env vars `GLOBUS_CLIENT_ID` and `GLOBUS_CLIENT_SECRET` to act as a Globus
  confidential client. It's best from a security perspective to run in this mode. I recommend relying on
  Globus service controls where possible.

## Run

There are two main ways to run this mcp server: 

* The simple way: specify services you want to use with `--services` and `--max-access`.
* The careful way: use Warden to pick specific sdk methods and how they can be called

```
# from a checkout of this repository:
uv run globus-sdk-mcp                           # default services (auth, transfer, search, flows, compute), no restrictions, stdio transport
uv run globus-sdk-mcp --services transfer flows # exactly these services (or `all`)
uv run globus-sdk-mcp --max-access read         # read-only: write and destructive tools are not registered
uv run globus-sdk-mcp --warden warden.tutorial-transfer.example.yaml  # only what the config allows
```

### HTTP mode

By default the client starts the server itself and talks to it over stdio. To run one long-lived
server that several clients connect to, use streamable HTTP:

```
uv run globus-sdk-mcp --transport http --tokens-file tokens.txt   # http://127.0.0.1:8000/mcp
uv run globus-sdk-mcp --transport http --tokens-file tokens.txt --port 9000 --path /globus
claude mcp add --transport http globus http://127.0.0.1:8000/mcp --header "Authorization: Bearer <token>"
```

HTTP mode requires bearer tokens (see [Requiring a bearer token](#requiring-a-bearer-token)); to
serve without any, pass `--no-auth` explicitly. `--host`, `--port`, `--path`, `--tokens-file` and
`--no-auth` only work with `--transport http`. The server listens on this machine only unless you
pass another `--host`.

## Adding Limits to the MCP Server

Options `--services` and `--max-access` can be used together to combine types of methods accross
services. For instance, `--services transfer --max-access read` gives you all the
read-only transfer tools.

Warden with an `allow` section provides selecting individual methods across services, a stricter
alternative to `--services`.

Use `--show-permissions` to see parsed configuration rules before you run the server. 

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

Warden gives you an audit log, rate-limits, approval rules, an allow-deny list for specific methods,
and payload restrictions for some Globus resources such as collections and paths, Compute endpoints, functions, and some others.

Use `--show-permissions` to check what a configuration permits before you run it. It prints each
permitted method with its access level, any approval or rate limit that applies, and the resource
rules (collection paths, flows, indices, Compute endpoints, and so on) that govern it, then exits
without starting the server:

```bash
uv run globus-sdk-mcp --warden warden.yaml --show-permissions
```

A simple example is here: `warden.tutorial-transfer.example.yaml`
A full list of methods and resources is here: `warden.full.example.yaml`


### Context

Context depends on which services or methods you configure. With the default services, the
tool list takes roughly 8K tokens, or roughly 5K with `--max-access read`. Most methods are
`deferred`, such that they are not automatically loaded into context. The downside is your
LLM may need to search for the methods it needs, but this is a nice easy middle-ground that
provides broad access to tools without adding additional context.

If you want to minimize your context, use `--services` to load only the services you need, or use 
Warden to restrict down to only individual methods you want to use.

### Requiring a bearer token

HTTP mode **refuses to start without at least one bearer token** (an empty or missing token file,
or an empty `GLOBUS_SDK_MCP_TOKENS`, counts as none). Otherwise whoever could reach the port would
act with the server's Globus identity (the client credentials, or the login it was started with),
limited only by `--max-access` and the warden. Give the server a list of the tokens it accepts, in
a file (one per line, `#` comments allowed), in the environment, or both:

```
python -c 'import secrets; print(secrets.token_urlsafe(32))' >> tokens.txt   # one per client
chmod 600 tokens.txt
uv run globus-sdk-mcp --transport http --tokens-file tokens.txt

GLOBUS_SDK_MCP_TOKENS=token-one,token-two uv run globus-sdk-mcp --transport http
```

Every request must then send `Authorization: Bearer <token>` with one of them, or it gets a 401
before reaching any MCP code. For Claude Code:

```
claude mcp add --transport http globus http://127.0.0.1:8000/mcp --header "Authorization: Bearer <token>"
```
