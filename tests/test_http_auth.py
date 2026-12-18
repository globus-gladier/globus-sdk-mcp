"""Bearer-token auth for HTTP mode: loading the accepted tokens, and refusing other requests."""

import os
import sys

import pytest
from starlette.testclient import TestClient

from globus_sdk_mcp import server
from globus_sdk_mcp.http import (
    TOKENS_ENV_VAR,
    BearerTokenMiddleware,
    build_app,
    load_tokens,
    parse_tokens,
)
from globus_sdk_mcp.policy import Policy

GOOD = "a-long-enough-token-1234"
OTHER = "another-long-token-5678"

# -- loading tokens -----------------------------------------------------------------------------


def test_tokens_are_split_on_commas_and_lines_and_comments_are_skipped():
    text = f"# team tokens\n{GOOD}, {OTHER}\n\n   \n  # old\n"
    assert parse_tokens(text, "x") == [GOOD, OTHER]


def test_short_tokens_are_refused_with_a_way_to_make_a_good_one():
    with pytest.raises(ValueError, match=r"x: 1 token\(s\) shorter than 16.*token_urlsafe"):
        parse_tokens(f"{GOOD},short", "x")


def test_tokens_come_from_the_environment_and_a_file_combined_without_duplicates(tmp_path):
    file = tmp_path / "tokens"
    file.write_text(f"{OTHER}\n{GOOD}\n")
    file.chmod(0o600)
    assert load_tokens(file, {TOKENS_ENV_VAR: GOOD}) == [GOOD, OTHER]


def test_no_tokens_anywhere_means_none_required():
    assert load_tokens(None, {}) == []


def test_an_unreadable_or_empty_tokens_file_is_an_error_not_an_open_server(tmp_path):
    with pytest.raises(ValueError, match="can't read the tokens file"):
        load_tokens(tmp_path / "missing", {})
    empty = tmp_path / "empty"
    empty.write_text("# nothing here\n")
    with pytest.raises(ValueError, match="has no tokens"):
        load_tokens(empty, {})


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")
def test_a_tokens_file_others_can_read_gets_a_warning(tmp_path, capsys):
    file = tmp_path / "tokens"
    file.write_text(GOOD + "\n")
    file.chmod(0o644)
    load_tokens(file, {})
    assert "chmod 600" in capsys.readouterr().err
    file.chmod(0o600)
    load_tokens(file, {})
    assert capsys.readouterr().err == ""


# -- the check itself ---------------------------------------------------------------------------


@pytest.fixture
def client() -> TestClient:
    mcp = server.create_server(["transfer"], Policy(max_access="read"))
    app = build_app(mcp, host="127.0.0.1", path="/mcp", tokens=[GOOD, OTHER])
    with TestClient(app, base_url="http://127.0.0.1:8000") as c:
        yield c


INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "t", "version": "0"},
    },
}
HEADERS = {"accept": "application/json, text/event-stream"}


def post(client: TestClient, **headers: str):
    return client.post("/mcp", json=INIT, headers={**HEADERS, **headers})


def test_a_request_with_no_token_is_refused(client):
    r = post(client)
    assert r.status_code == 401
    assert r.headers["www-authenticate"].startswith("Bearer")
    assert "serverInfo" not in r.text


@pytest.mark.parametrize(
    "authorization",
    [
        "Bearer wrong-token-0000000000",
        f"Bearer {GOOD}x",
        f"Bearer {GOOD[:-1]}",
        "Bearer ",
        "Bearer",
        GOOD,  # no scheme
        f"Basic {GOOD}",
        f"Token {GOOD}",
    ],
)
def test_a_wrong_or_malformed_token_is_refused(client, authorization):
    assert post(client, authorization=authorization).status_code == 401


@pytest.mark.parametrize("token", [GOOD, OTHER])
@pytest.mark.parametrize("scheme", ["Bearer", "bearer", "BEARER"])
def test_every_listed_token_is_accepted(client, token, scheme):
    r = post(client, authorization=f"{scheme} {token}")
    assert r.status_code == 200 and "serverInfo" in r.text


def test_the_refusal_does_not_say_whether_a_token_was_close(client):
    a = post(client, authorization="Bearer nope-nope-nope-nope")
    b = post(client)
    assert a.json() == b.json()


def test_without_tokens_the_app_is_not_wrapped():
    mcp = server.create_server(["transfer"], Policy(max_access="read"))
    assert not isinstance(build_app(mcp, host="127.0.0.1", path="/mcp"), BearerTokenMiddleware)


def test_the_middleware_needs_a_token_to_be_useful():
    with pytest.raises(ValueError):
        BearerTokenMiddleware(lambda *a: None, [])  # type: ignore[arg-type]


# -- wiring in main() ---------------------------------------------------------------------------


def run_main(monkeypatch, tmp_path, *argv: str, env: str | None = None) -> list[dict]:
    served: list[dict] = []
    monkeypatch.setattr(server, "create_server", lambda *a, **k: object())
    monkeypatch.setattr(server, "serve_http", lambda srv, **kw: served.append(kw))
    monkeypatch.delenv(TOKENS_ENV_VAR, raising=False)
    if env:
        monkeypatch.setenv(TOKENS_ENV_VAR, env)
    monkeypatch.setattr(sys, "argv", ["x", "--services", "transfer", *argv])
    server.main()
    return served


def test_http_mode_passes_the_tokens_from_the_file_and_environment(monkeypatch, tmp_path, capsys):
    file = tmp_path / "tokens"
    file.write_text(OTHER + "\n")
    file.chmod(0o600)
    [kw] = run_main(
        monkeypatch, tmp_path, "--transport", "http", "--tokens-file", str(file), env=GOOD
    )
    assert kw["tokens"] == [GOOD, OTHER]
    err = capsys.readouterr().err
    assert "2 bearer token(s) accepted" in err and GOOD not in err and OTHER not in err


def test_http_mode_refuses_to_start_without_tokens(monkeypatch, tmp_path):
    with pytest.raises(SystemExit, match="needs at least one bearer token"):
        run_main(monkeypatch, tmp_path, "--transport", "http")


@pytest.mark.parametrize("env", ["", " , ,"])
def test_an_empty_token_variable_does_not_turn_authentication_off(monkeypatch, tmp_path, env):
    with pytest.raises(SystemExit, match="needs at least one bearer token"):
        run_main(monkeypatch, tmp_path, "--transport", "http", env=env)


def test_no_auth_serves_without_tokens_and_says_so(monkeypatch, tmp_path, capsys):
    [kw] = run_main(monkeypatch, tmp_path, "--transport", "http", "--no-auth")
    assert kw["tokens"] == []
    assert "authentication is OFF" in capsys.readouterr().err


def test_no_auth_conflicts_with_configured_tokens(monkeypatch, tmp_path):
    with pytest.raises(SystemExit, match="conflicts"):
        run_main(monkeypatch, tmp_path, "--transport", "http", "--no-auth", env=GOOD)


def test_no_auth_only_works_with_http(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["x", "--no-auth"])
    with pytest.raises(SystemExit):
        server.parse_arguments()
    assert "--no-auth only work with --transport http" in capsys.readouterr().err


def test_a_bad_tokens_file_stops_the_server_from_starting(monkeypatch, tmp_path):
    with pytest.raises(SystemExit, match="can't read the tokens file"):
        run_main(
            monkeypatch, tmp_path, "--transport", "http", "--tokens-file", str(tmp_path / "nope")
        )


def test_tokens_over_a_public_address_warn_about_plain_http(monkeypatch, tmp_path, capsys):
    run_main(monkeypatch, tmp_path, "--transport", "http", "--host", "0.0.0.0", env=GOOD)
    err = capsys.readouterr().err
    assert "unencrypted" in err and "no authentication" not in err


def test_the_tokens_file_only_works_with_http(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(sys, "argv", ["x", "--tokens-file", "t"])
    with pytest.raises(SystemExit):
        server.parse_arguments()
    assert "--tokens-file only work with --transport http" in capsys.readouterr().err


def test_the_environment_variable_is_ignored_with_a_note_for_stdio(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(
        server, "create_server", lambda *a, **k: type("S", (), {"run": lambda *a, **k: None})()
    )
    monkeypatch.setenv(TOKENS_ENV_VAR, GOOD)
    monkeypatch.setattr(sys, "argv", ["x", "--services", "transfer"])
    server.main()
    assert "ignored with --transport stdio" in capsys.readouterr().err
    assert os.environ[TOKENS_ENV_VAR] == GOOD
