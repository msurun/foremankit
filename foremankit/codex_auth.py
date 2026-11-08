"""Read ChatGPT credentials without changing Codex's credential storage.
Delegate refreshes to the official CLI because refresh tokens rotate.
"""
from __future__ import annotations

import base64
import binascii
import json
import math
import os
import time
from collections.abc import Callable
from pathlib import Path

from .agent_runner import CodexRunner, RunnerError

AUTH_CLAIM = "https://api.openai.com/auth"
LOGIN_MESSAGE = "Run codex login with a ChatGPT account, then try again."
REFRESH_MESSAGE = "Codex could not refresh credentials; run codex login and retry."
REFRESH_TIMEOUT_S = 60
REFRESH_MODEL = "gpt-5.1-codex-mini"
JWT_SEGMENT_COUNT = 3
BASE64_BLOCK_SIZE = 4


class CodexAuthError(RuntimeError):
    """Credentials cannot be read or refreshed safely."""


def auth_path() -> Path:
    """Return the credential path selected by CODEX_HOME or the Codex default."""
    return Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex"))) / "auth.json"


def _read_auth() -> dict:
    """Read JSON without including file contents or paths in errors."""
    try:
        document = json.loads(auth_path().read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        raise CodexAuthError(LOGIN_MESSAGE) from None
    if not isinstance(document, dict) or document.get("auth_mode") != "chatgpt":
        raise CodexAuthError(LOGIN_MESSAGE)
    return document


def _token_claims(access_token: str) -> dict:
    """Decode claims for expiry metadata, without authenticating the JWT."""
    try:
        segments = access_token.split(".")
        if len(segments) != JWT_SEGMENT_COUNT:
            raise ValueError("Invalid JWT structure")
        payload = segments[1]
        padding = "=" * (-len(payload) % BASE64_BLOCK_SIZE)
        decoded = base64.b64decode(payload + padding, altchars=b"-_", validate=True)
        claims = json.loads(decoded)
    except (ValueError, UnicodeError, binascii.Error):
        raise CodexAuthError(LOGIN_MESSAGE) from None
    if not isinstance(claims, dict):
        raise CodexAuthError(LOGIN_MESSAGE)
    return claims


def _required_text(value: object) -> str:
    """Require a nonempty credential field without exposing its value."""
    if not isinstance(value, str) or not value.strip():
        raise CodexAuthError(LOGIN_MESSAGE)
    return value


def _expiry(claims: dict) -> float:
    """Return JWT exp as finite epoch seconds; reject ambiguous coercions."""
    expiry = claims.get("exp")
    if isinstance(expiry, bool) or not isinstance(expiry, (int, float)):
        raise CodexAuthError(LOGIN_MESSAGE)
    try:
        seconds = float(expiry)
    except OverflowError:
        raise CodexAuthError(LOGIN_MESSAGE) from None
    if not math.isfinite(seconds):
        raise CodexAuthError(LOGIN_MESSAGE)
    return seconds


def load_credentials() -> dict:
    """Return access token, account identifier and expiry, or raise CodexAuthError."""
    tokens = _read_auth().get("tokens")
    if not isinstance(tokens, dict):
        raise CodexAuthError(LOGIN_MESSAGE)
    access_token = _required_text(tokens.get("access_token"))
    claims = _token_claims(access_token)
    namespace = claims.get(AUTH_CLAIM)
    account_id = tokens.get("account_id")
    if not account_id and isinstance(namespace, dict):
        account_id = namespace.get("chatgpt_account_id")
    return {"access_token": access_token, "account_id": _required_text(account_id),
            "expires_at": _expiry(claims)}


def _refresh_with_codex() -> None:
    """Use a bounded official CLI run so only Codex rotates its own credentials."""
    runner = CodexRunner("codex", REFRESH_MODEL)
    try:
        result = runner.run("Reply OK without using tools or reading files.",
                            auth_path().parent, REFRESH_TIMEOUT_S)
    except (RunnerError, OSError):
        raise CodexAuthError(REFRESH_MESSAGE) from None
    if result.timed_out or result.exit_code != 0:
        raise CodexAuthError(REFRESH_MESSAGE)


def ensure_fresh(refresher: Callable[[], object] | None = None, margin_s: float = 120) -> dict:
    """Reload after one CLI refresh when expiry is within margin_s seconds."""
    credentials = load_credentials()
    # JWT exp and time.time both use seconds since the Unix epoch.
    if credentials["expires_at"] <= time.time() + margin_s:
        try:
            (refresher or _refresh_with_codex)()
        except Exception:  # noqa: BLE001 - injected callbacks must not expose credential text
            # A third-party refresher may put credentials in its exception text.
            raise CodexAuthError(REFRESH_MESSAGE) from None
        credentials = load_credentials()
    return credentials


def request_headers(credentials: dict, session_id: str | None = None) -> dict:
    """Build the subscription backend headers, with optional conversation identity."""
    headers = {
        "Authorization": f"Bearer {_required_text(credentials.get('access_token'))}",
        "chatgpt-account-id": _required_text(credentials.get("account_id")),
        "originator": "codex_cli_rs",
        "OpenAI-Beta": "responses=experimental",
        "Accept": "text/event-stream",
        "Content-Type": "application/json",
    }
    if session_id is not None:
        headers.update(session_id=session_id, conversation_id=session_id)
    return headers
