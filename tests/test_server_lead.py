"""Verify MCP delegation respects the active CLI lead's privacy ceiling.
Isolate home paths and routing so tests never invoke vendor CLIs or providers.
"""
from pathlib import Path
from unittest.mock import Mock

import anyio
import pytest

from foremankit import lead, server


@pytest.fixture
def isolated_router(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Mock:
    """Replace routing with a recorder and keep configuration under a temporary home."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.delenv(lead.LEAD_ENV, raising=False)
    monkeypatch.setattr(lead, "load_config", dict)
    router_factory = Mock()
    monkeypatch.setattr(server, "router", router_factory)
    monkeypatch.setattr(server, "format_result", lambda result: "forwarded")
    return router_factory


@pytest.mark.parametrize("vendor,sensitivity", [
    ("codex", "private"), ("agy", "private"),
    ("opencode", "internal"), ("opencode", "private"),
])
def test_requests_above_the_lead_ceiling_are_never_forwarded(
    vendor: str, sensitivity: str, isolated_router: Mock, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Refusal identifies the lead, requested sensitivity and permitted ceiling."""
    monkeypatch.setenv(lead.LEAD_ENV, vendor)
    message = anyio.run(server.delegate, "example task", "quick", sensitivity)
    assert "Refused" in message
    assert vendor in message
    assert sensitivity in message
    assert lead.ceiling(vendor) in message
    isolated_router.assert_not_called()


@pytest.mark.parametrize("vendor,sensitivity", [
    ("codex", "internal"), ("agy", "internal"), ("opencode", "normal"),
])
def test_requests_at_the_lead_ceiling_are_forwarded(
    vendor: str, sensitivity: str, isolated_router: Mock, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Eligible requests reach the router with their declared sensitivity."""
    monkeypatch.setenv(lead.LEAD_ENV, vendor)
    message = anyio.run(server.delegate, "example task", "quick", sensitivity)
    assert message == "forwarded"
    assert isolated_router.return_value.delegate.call_args.args == (
        "example task", "quick", sensitivity,
    )
    isolated_router.return_value.delegate.assert_called_once()


def test_private_requests_are_forwarded_when_no_lead_is_set(isolated_router: Mock) -> None:
    """An unset lead preserves routing's existing responsibility for private requests."""
    message = anyio.run(server.delegate, "example task", "quick", "private")
    assert message == "forwarded"
    isolated_router.return_value.delegate.assert_called_once()


@pytest.mark.parametrize("vendor", ["codex", "agy"])
def test_a_configured_lower_ceiling_refuses_internal_requests(
    vendor: str, isolated_router: Mock, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Use the real ceiling API so routing configuration can tighten lead policy."""
    monkeypatch.setenv(lead.LEAD_ENV, vendor)
    configuration = {"routing": {"agent_run": {vendor: {"max_sensitivity": "normal"}}}}
    monkeypatch.setattr(lead, "load_config", lambda: configuration)
    message = anyio.run(server.delegate, "example task", "quick", "internal")
    assert "Refused" in message
    assert "normal" in message
    isolated_router.assert_not_called()
