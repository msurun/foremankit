"""Exercise the panel lead commands with isolated home, state and executables.
These tests never launch vendor CLIs or read the user's global rules.
"""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from foremankit import lead, lead_rules, panel


@pytest.fixture(autouse=True)
def isolated_lead_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Keep all rules and settings under the test directory and disable real binaries."""
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setenv("FOREMANKIT_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("FOREMANKIT_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(lead.shutil, "which", lambda binary: None)
    monkeypatch.setattr(panel, "load_env", lambda: None)


def test_status_reports_all_vendors_and_private_sensitivity(
    tmp_path: Path, capsys: pytest.CaptureFixture,
) -> None:
    """Missing binaries and an explicit private marker remain visible in JSON status."""
    (tmp_path / ".foremankit").mkdir()
    (tmp_path / ".foremankit/sensitivity").write_text("private", encoding="utf-8")
    panel.main(["lead-status"])
    result = json.loads(capsys.readouterr().out)
    assert result == {"lead": "claude", "repo_sensitivity": "private", "vendors": [
        {"id": "claude", "available": False, "ceiling": "private", "rules_installed": False},
        {"id": "external", "available": False, "ceiling": "private", "rules_installed": False},
        {"id": "codex", "available": False, "ceiling": "internal", "rules_installed": False},
        {"id": "agy", "available": False, "ceiling": "internal", "rules_installed": False},
        {"id": "opencode", "available": False, "ceiling": "normal", "rules_installed": False},
    ]}


@pytest.mark.parametrize("vendor", lead.VENDORS)
def test_selection_persists_the_requested_vendor(
    vendor: str, capsys: pytest.CaptureFixture,
) -> None:
    """Every supported lead can be saved through the panel command."""
    panel.main(["lead-set", vendor])
    assert json.loads(capsys.readouterr().out) == {"lead": vendor}
    assert lead.get_lead() == vendor


@pytest.mark.parametrize("vendor", lead.CLI_VENDORS)
def test_rules_install_and_uninstall_report_owned_state(
    vendor: str, capsys: pytest.CaptureFixture,
) -> None:
    """The panel delegates rule changes and reports JSON-compatible paths and booleans."""
    panel.main(["lead-rules", "install", vendor])
    assert json.loads(capsys.readouterr().out) == {
        "path": str(lead_rules.rules_path(vendor)), "rules_installed": True}
    assert panel.lead_rules_installed(vendor)
    panel.main(["lead-rules", "uninstall", vendor])
    assert json.loads(capsys.readouterr().out) == {"removed": True, "rules_installed": False}
    assert not panel.lead_rules_installed(vendor)


def test_unrelated_shared_rules_are_not_reported_as_installed(tmp_path: Path) -> None:
    """A user's existing AGENTS.md does not imply ForemanKit ownership."""
    path = lead_rules.rules_path("codex")
    path.parent.mkdir()
    path.write_text("User instructions\n", encoding="utf-8")
    assert panel.lead_rules_installed("codex") is False


def test_launch_returns_the_plan_without_starting_a_process(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture,
) -> None:
    """A permitted launch returns argv and environment without running the CLI."""
    (tmp_path / ".foremankit").mkdir()
    (tmp_path / ".foremankit/sensitivity").write_text("internal", encoding="utf-8")
    binary = str(tmp_path / "codex.exe")
    monkeypatch.setattr(lead.shutil, "which", lambda name: binary)
    process = Mock(side_effect=AssertionError("Panel must only plan a launch"))
    monkeypatch.setattr(lead.subprocess, "run", process)
    monkeypatch.setattr(lead.subprocess, "Popen", process)
    panel.main(["lead-launch", "codex", "--cwd", str(tmp_path)])
    result = json.loads(capsys.readouterr().out)
    assert result["ok"] is True and result["command"] == [binary]
    assert result["cwd"] == str(tmp_path.resolve())
    assert result["env"]["FOREMANKIT_LEAD"] == "codex"
    process.assert_not_called()


@pytest.mark.parametrize("vendor", lead.VENDORS)
def test_launch_reports_refusal_as_json(
    vendor: str, tmp_path: Path, capsys: pytest.CaptureFixture,
) -> None:
    """A private repository or non-CLI lead yields the lead module's refusal."""
    panel.main(["lead-launch", vendor, "--cwd", str(tmp_path)])
    result = json.loads(capsys.readouterr().out)
    assert result["ok"] is False and result["reason"] and result["command"] == []


def test_status_reads_workspace_and_configured_binary(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture,
) -> None:
    """Availability means executable discovery and does not depend on sensitivity."""
    (tmp_path / "routing.yaml").write_text(
        "agent_run:\n  codex:\n    binary: custom-codex\n    max_sensitivity: normal\n",
        encoding="utf-8")
    monkeypatch.setattr(lead.shutil, "which", lambda name: str(tmp_path / name))
    lead_rules.install("codex")
    panel.main(["lead-status", "--cwd", str(tmp_path)])
    result = json.loads(capsys.readouterr().out)
    assert result["vendors"][2] == {
        "id": "codex", "available": True, "ceiling": "normal", "rules_installed": True}


@pytest.mark.parametrize("arguments", [
    ["lead-set", "unknown"], ["lead-launch", "codex"],
    ["lead-rules", "install", "claude"], ["lead-rules", "replace", "codex"],
])
def test_invalid_lead_arguments_are_rejected(arguments: list[str]) -> None:
    """Argparse rejects unsupported actions, vendors and missing launch paths."""
    with pytest.raises(SystemExit, match="2"):
        panel.main(arguments)
