"""Exercise subscription gateway routing with a synthetic Responses backend.
All credentials and upstream events are fake; no login or network is needed.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest
from starlette.requests import Request

from foremankit import codex_auth, gateway, upstream

TOKEN = "synthetic-secret-token"
UPSTREAM = {"format": "chatgpt", "auth": "codex", "base_url": "https://example.test/codex",
            "models": {"sonnet": "gpt-5-codex", "haiku": "gpt-5-codex"}}
EVENTS = ('data: {"type":"response.output_text.delta","delta":"Hello"}\n\n'
          'data: {"type":"response.completed","response":{"usage":'
          '{"input_tokens":4,"output_tokens":1}}}\n\n')


@pytest.fixture
def configured(monkeypatch: pytest.MonkeyPatch) -> dict:
    """Disable unrelated stateful hooks and provide synthetic credentials."""
    monkeypatch.setattr(codex_auth, "ensure_fresh", lambda: {
        "access_token": TOKEN, "account_id": "synthetic-account"})
    monkeypatch.setattr(gateway, "record_external_main_loop", lambda *args: None)
    monkeypatch.setattr(gateway, "model_id_for", lambda provider, alias: alias)
    monkeypatch.setattr(gateway, "orchestrator_budget_refusal", lambda: pytest.fail("budget used"))
    return {**gateway.DEFAULTS, "context_stop": {"enabled": False}}


def request_for(path: str = "/v1/messages") -> Request:
    """Build a request with client credentials that must never reach the backend."""
    return Request({"type": "http", "method": "POST", "scheme": "http",
                    "server": ("localhost", 80), "path": path, "query_string": b"beta=true",
                    "headers": [(b"authorization", b"Bearer client-secret"),
                                (b"x-api-key", b"client-key")]})


async def round_trip(config: dict, streaming: bool, status: int = 200) -> tuple:
    """Send one gateway request through an in-memory backend and consume its answer."""
    captured = []

    def respond(request: httpx.Request) -> httpx.Response:
        """Return synthetic SSE or a deliberately secret-bearing error."""
        captured.append(request)
        body = EVENTS if status == 200 else json.dumps({"error": {
            "code": "usage_limit_reached", "message": TOKEN}})
        return httpx.Response(status, text=body)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        original, gateway.client = gateway.client, client
        try:
            body = json.dumps({"model": "fm-codex", "stream": streaming,
                               "messages": [{"role": "user", "content": "Hi"}]}).encode()
            response = await gateway.handle_external(request_for(), body, config, ("codex", UPSTREAM))
            content = await consume(response)
            return response, content, captured
        finally:
            gateway.client = original


async def consume(response: object) -> bytes:
    """Read either response shape without requiring an ASGI server."""
    if hasattr(response, "body"):
        return response.body
    return b"".join([chunk async for chunk in response.body_iterator])


def test_streaming_round_trip_uses_the_responses_endpoint(configured: dict) -> None:
    """SSE is translated while URL queries and client credentials are discarded."""
    response, content, captured = asyncio.run(round_trip(configured, True))
    assert response.status_code == 200
    assert b"text_delta" in content and b"Hello" in content and b"message_stop" in content
    assert str(captured[0].url) == "https://example.test/codex/responses"
    assert captured[0].headers["authorization"] == f"Bearer {TOKEN}"
    assert "x-api-key" not in captured[0].headers
    assert "client-secret" not in str(captured[0].headers)


def test_non_streaming_clients_receive_a_collected_message(configured: dict) -> None:
    """JSON clients still use mandatory upstream streaming without budget accounting."""
    _, content, captured = asyncio.run(round_trip(configured, False))
    assert json.loads(content)["content"] == [{"type": "text", "text": "Hello"}]
    assert json.loads(captured[0].content)["stream"] is True


def test_usage_limit_is_sanitized_and_keeps_429(configured: dict, capsys: object) -> None:
    """Quota handling receives the status without backend secrets in logs or output."""
    response, content, _ = asyncio.run(round_trip(configured, False, 429))
    assert response.status_code == 429
    assert json.loads(content)["error"]["type"] == "rate_limit_error"
    assert TOKEN not in content.decode() + capsys.readouterr().out


def test_authentication_errors_do_not_echo_exception_secrets(
    configured: dict, monkeypatch: pytest.MonkeyPatch, capsys: object,
) -> None:
    """Credential failures are Anthropic errors even if injected errors contain secrets."""
    def fail_auth() -> dict:
        """Simulate an unsafe third-party authentication exception."""
        raise codex_auth.CodexAuthError(TOKEN)

    monkeypatch.setattr(codex_auth, "ensure_fresh", fail_auth)
    response, content, captured = asyncio.run(round_trip(configured, False))
    assert response.status_code == 401
    assert captured == []
    assert TOKEN not in content.decode() + capsys.readouterr().out


def test_codex_is_disabled_in_the_shipped_configuration() -> None:
    """Adding the picker entry does not authorize subscription requests by default."""
    config = gateway._read_yaml(Path(__file__).parents[1] / "config/orchestrator.yaml")
    declared = config["upstreams"]["codex"]
    assert declared["enabled"] is False
    assert "disabled" in gateway.external_refusal("codex", declared)
    assert config["model_routes"]["fm-codex"]["upstream"] == "codex"


def test_count_tokens_is_answered_locally(configured: dict) -> None:
    """The subscription backend has no Anthropic token-counting route."""
    call = gateway.Call("/v1/messages/count_tokens", "fm-codex", False, 0, chatgpt=True)
    response = gateway.local_answer(call, request_for(call.path), {"messages": []})
    assert response.status_code == 200
    assert "input_tokens" in json.loads(response.body)


def test_codex_switch_does_not_require_an_api_key() -> None:
    """Subscription auth has no key_env setting."""
    assert upstream._missing_key_error("codex", UPSTREAM) is None
