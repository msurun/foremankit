"""Exercise read-only Codex authentication with synthetic unsigned tokens.
All credential paths and refresh operations are isolated from real accounts.
"""
import base64
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from foremankit import codex_auth
from foremankit.agent_runner import RunnerResult

NOW_S = 1000
FUTURE_S = 2000
NEAR_EXPIRY_S = 1100
SECRET = "synthetic-secret-never-echo"


def _unsigned_token(claims: dict) -> str:
    """Build an intentionally unsigned JWT to verify metadata-only parsing."""
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"eyJhbGciOiJub25lIn0.{payload}."


def _document(expiry: object = FUTURE_S) -> dict:
    """Return synthetic ChatGPT storage with an account claim."""
    claims = {"exp": expiry, codex_auth.AUTH_CLAIM: {"chatgpt_account_id": "claim-account"}}
    return {"auth_mode": "chatgpt", "tokens": {"access_token": _unsigned_token(claims)}}


@pytest.fixture
def auth_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Redirect every credential read to a temporary synthetic file."""
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setattr(codex_auth.time, "time", lambda: NOW_S)
    path = tmp_path / "auth.json"
    path.write_text(json.dumps(_document()), encoding="utf-8")
    return path


def test_codex_home_selects_the_auth_file(auth_file: Path) -> None:
    """Honor the explicit home instead of using the real user's home."""
    assert codex_auth.auth_path() == auth_file


def test_unsigned_jwt_provides_account_and_epoch_expiry(auth_file: Path) -> None:
    """Read metadata without requiring a valid signature."""
    credentials = codex_auth.load_credentials()
    assert credentials == {"access_token": _document()["tokens"]["access_token"],
                           "account_id": "claim-account", "expires_at": float(FUTURE_S)}
    assert isinstance(credentials["expires_at"], float)


def test_explicit_account_takes_precedence(auth_file: Path) -> None:
    """Prefer the stored identifier when the claim differs."""
    document = _document()
    document["tokens"]["account_id"] = "stored-account"
    auth_file.write_text(json.dumps(document), encoding="utf-8")
    assert codex_auth.load_credentials()["account_id"] == "stored-account"


def test_missing_file_has_an_actionable_error(auth_file: Path) -> None:
    """Missing file storage should direct the owner to login."""
    auth_file.unlink()
    with pytest.raises(codex_auth.CodexAuthError, match="codex login"):
        codex_auth.load_credentials()


@pytest.mark.parametrize("document", [
    {"auth_mode": "apikey", "OPENAI_API_KEY": SECRET},
    {"tokens": {"access_token": SECRET}},
    {"auth_mode": "chatgpt"},
    {"auth_mode": "chatgpt", "tokens": {}},
    {"auth_mode": "chatgpt", "tokens": {"access_token": SECRET}},
    {"auth_mode": "chatgpt", "tokens": {"access_token": _unsigned_token({"exp": FUTURE_S})}},
    [],
])
def test_invalid_storage_never_exposes_secrets(auth_file: Path, document: object) -> None:
    """Reject wrong modes, missing fields and malformed storage safely."""
    auth_file.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(codex_auth.CodexAuthError) as caught:
        codex_auth.load_credentials()
    assert SECRET not in str(caught.value)
    assert str(caught.value) == codex_auth.LOGIN_MESSAGE


@pytest.mark.parametrize("expiry", [None, "2000", True, [], float("nan"), float("inf")])
def test_invalid_expiry_is_rejected(auth_file: Path, expiry: object) -> None:
    """Only finite numeric epoch seconds are accepted."""
    auth_file.write_text(json.dumps(_document(expiry)), encoding="utf-8")
    with pytest.raises(codex_auth.CodexAuthError, match="codex login"):
        codex_auth.load_credentials()


def test_invalid_json_does_not_echo_its_contents(auth_file: Path) -> None:
    """JSON parser diagnostics must not reveal storage text."""
    auth_file.write_text(SECRET, encoding="utf-8")
    with pytest.raises(codex_auth.CodexAuthError) as caught:
        codex_auth.load_credentials()
    assert SECRET not in str(caught.value)
    assert caught.value.__suppress_context__


@pytest.mark.parametrize("expiry, expected_calls", [(FUTURE_S, 0), (NEAR_EXPIRY_S, 1),
                                                   (NOW_S + 120, 1), (NOW_S - 1, 1)])
def test_refresh_only_runs_near_expiry_without_writes(
    auth_file: Path, expiry: int, expected_calls: int,
) -> None:
    """Loading and refreshing must preserve both bytes and nanosecond mtime."""
    auth_file.write_text(json.dumps(_document(expiry)), encoding="utf-8")
    original_bytes = auth_file.read_bytes()
    original_mtime = auth_file.stat().st_mtime_ns
    refresher = Mock()
    credentials = codex_auth.ensure_fresh(refresher)
    assert refresher.call_count == expected_calls
    assert credentials["expires_at"] == expiry
    assert auth_file.read_bytes() == original_bytes
    assert auth_file.stat().st_mtime_ns == original_mtime


def test_refresh_reloads_the_cli_owned_file(auth_file: Path) -> None:
    """Only the injected CLI stand-in changes storage."""
    auth_file.write_text(json.dumps(_document(NEAR_EXPIRY_S)), encoding="utf-8")
    refresher = Mock(side_effect=lambda: auth_file.write_text(json.dumps(_document())))
    assert codex_auth.ensure_fresh(refresher)["expires_at"] == FUTURE_S
    refresher.assert_called_once_with()


def test_refresher_errors_do_not_expose_secrets(auth_file: Path) -> None:
    """Injected failures are replaced with safe instructions."""
    auth_file.write_text(json.dumps(_document(NEAR_EXPIRY_S)), encoding="utf-8")
    with pytest.raises(codex_auth.CodexAuthError) as caught:
        codex_auth.ensure_fresh(Mock(side_effect=RuntimeError(SECRET)))
    assert SECRET not in str(caught.value)
    assert caught.value.__suppress_context__


def test_default_refresh_uses_a_bounded_runner(
    auth_file: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Stub the official CLI rather than starting a paid or network operation."""
    auth_file.write_text(json.dumps(_document(NEAR_EXPIRY_S)), encoding="utf-8")
    runner = Mock()
    runner.run.return_value = RunnerResult("OK")
    monkeypatch.setattr(codex_auth, "CodexRunner", Mock(return_value=runner))
    codex_auth.ensure_fresh()
    assert runner.run.call_args.args[1:] == (auth_file.parent, codex_auth.REFRESH_TIMEOUT_S)


def test_headers_match_the_documented_backend_shape() -> None:
    """Emit the bearer and subscription headers without an API key."""
    credentials = {"access_token": SECRET, "account_id": "account"}
    assert codex_auth.request_headers(credentials) == {
        "Authorization": f"Bearer {SECRET}", "chatgpt-account-id": "account",
        "originator": "codex_cli_rs", "OpenAI-Beta": "responses=experimental",
        "Accept": "text/event-stream", "Content-Type": "application/json",
    }


def test_session_identity_is_shared_by_both_headers() -> None:
    """Follow the spec's third-party session header pair."""
    headers = codex_auth.request_headers({"access_token": SECRET, "account_id": "a"}, "s")
    assert headers["session_id"] == headers["conversation_id"] == "s"
