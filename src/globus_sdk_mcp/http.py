"""Serving over HTTP, optionally behind static bearer tokens.

The tokens are chosen by whoever runs the server and handed to its clients; there is no OAuth flow
and no link to Globus tokens. A request must carry `Authorization: Bearer <token>` with a token on
the list, or it is refused with 401 before it reaches any MCP code.
"""

import hashlib
import hmac
import os
import stat
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

TOKENS_ENV_VAR = "GLOBUS_SDK_MCP_TOKENS"
MIN_TOKEN_LENGTH = 16  # secrets.token_urlsafe(32) is 43; anything much shorter is guessable


def parse_tokens(text: str, source: str) -> list[str]:
    """Tokens separated by commas and/or newlines. Blank entries and `#` lines are skipped."""
    tokens = []
    for line in text.splitlines():
        if line.lstrip().startswith("#"):
            continue
        tokens += [t.strip() for t in line.split(",") if t.strip()]
    too_short = [t for t in tokens if len(t) < MIN_TOKEN_LENGTH]
    if too_short:
        raise ValueError(
            f"{source}: {len(too_short)} token(s) shorter than {MIN_TOKEN_LENGTH} characters."
            " Make one with: python -c 'import secrets; print(secrets.token_urlsafe(32))'"
        )
    return tokens


def load_tokens(file: Path | None = None, environ: Mapping[str, str] | None = None) -> list[str]:
    """The accepted tokens from `GLOBUS_SDK_MCP_TOKENS` (comma separated) and/or a file (one per
    line). Empty means no token is required."""
    env = os.environ if environ is None else environ
    tokens = parse_tokens(env.get(TOKENS_ENV_VAR, ""), TOKENS_ENV_VAR)
    if file is not None:
        try:
            text = file.read_text(encoding="utf-8")
            mode = file.stat().st_mode
        except OSError as e:
            raise ValueError(f"can't read the tokens file {file}: {e.strerror}") from e
        if mode & (stat.S_IRWXG | stat.S_IRWXO):
            print(
                f"warning: {file} is readable by other users; run: chmod 600 {file}",
                file=sys.stderr,
            )
        tokens += parse_tokens(text, str(file))
        if not tokens:
            raise ValueError(f"the tokens file {file} has no tokens in it")
    return list(dict.fromkeys(tokens))  # without duplicates, in order


class BearerTokenMiddleware:
    """Refuses any HTTP request that doesn't carry one of the accepted bearer tokens."""

    def __init__(self, app: ASGIApp, tokens: Iterable[str]) -> None:
        self.app = app
        # Compare digests, so every comparison takes the same time whatever the token's length.
        self._digests = [hashlib.sha256(t.encode()).digest() for t in tokens]
        if not self._digests:
            raise ValueError("BearerTokenMiddleware needs at least one token")

    def accepts(self, presented: str) -> bool:
        digest = hashlib.sha256(presented.encode()).digest()
        matches = [hmac.compare_digest(digest, known) for known in self._digests]
        return any(matches)  # a list, not a generator, so every token is always compared

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = dict(scope["headers"])
        scheme, _, presented = headers.get(b"authorization", b"").decode("latin-1").partition(" ")
        if scheme.lower() == "bearer" and presented.strip() and self.accepts(presented.strip()):
            await self.app(scope, receive, send)
            return
        response = JSONResponse(
            {"error": "unauthorized", "message": "A valid bearer token is required."},
            status_code=401,
            headers={"WWW-Authenticate": 'Bearer realm="globus-sdk-mcp"'},
        )
        await response(scope, receive, send)


def build_app(server: MCPServer, *, host: str, path: str, tokens: Iterable[str] = ()) -> ASGIApp:
    """The server's streamable HTTP app, behind the token check when there are tokens."""
    app = server.streamable_http_app(streamable_http_path=path, host=host)
    tokens = list(tokens)
    return BearerTokenMiddleware(app, tokens) if tokens else app


def serve(
    server: MCPServer, *, host: str, port: int, path: str, tokens: Iterable[str] = ()
) -> None:
    import uvicorn

    app = build_app(server, host=host, path=path, tokens=tokens)
    uvicorn.run(app, host=host, port=port, log_level="info")
