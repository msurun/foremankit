"""Exercise lead selection and privacy policy with isolated repositories.
Fake executables and subprocess calls keep vendor installations untouched.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from foremankit import lead


@pytest.fixture(autouse=True)
def isolated_environment(tmp_path, monkeypatch):
    """Keep home, configuration, state and executable lookup inside the test sandbox."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("FOREMANKIT_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("FOREMANKIT_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setattr(lead, "load_config", dict)
    # Bound parent discovery so temporary repos cannot inherit checkout policy.
    marker = tmp_path / ".foremankit" / "sensitivity"
    marker.parent.mkdir()
    marker.write_text("private", encoding="utf-8")


@pytest.fixture
def fake_binaries(tmp_path, monkeypatch):
    """Resolve executable names only to harmless files created by this fixture."""
    binary = tmp_path / "fake-cli.exe"
    binary.write_text("fake executable; never run", encoding="utf-8")
    monkeypatch.setattr(lead.shutil, "which", lambda name: str(binary))
    return str(binary)


def make_repository(tmp_path, sensitivity):
    """Create a repository marker so parent checkouts cannot affect policy tests."""
    repository = tmp_path / "repository"
    marker = repository / ".foremankit" / "sensitivity"
    marker.parent.mkdir(parents=True)
    marker.write_text(sensitivity, encoding="utf-8")
    return repository


def test_vendor_names_match_the_contract():
    """Keep vendor ordering stable for callers that offer a selection."""
    assert lead.VENDORS == ("claude", "external", "codex", "agy", "opencode")


@pytest.mark.parametrize("vendor, expected", [
    ("claude", "private"), ("external", "private"), ("codex", "internal"),
    ("agy", "internal"), ("opencode", "normal"),
])
def test_default_ceilings_match_the_contract(vendor, expected):
    """Use the owner-approved default for each lead."""
    assert lead.ceiling(vendor) == expected


@pytest.mark.parametrize("vendor", ["codex", "agy"])
def test_configured_ceiling_can_restrict_internal_access(vendor, monkeypatch):
    """Honor a narrower runner policy for subscription leads."""
    configuration = {"routing": {"agent_run": {vendor: {"max_sensitivity": "normal"}}}}
    monkeypatch.setattr(lead, "load_config", lambda: configuration)
    assert lead.ceiling(vendor) == "normal"


def test_selection_is_persisted_in_the_configured_state_directory(tmp_path):
    """Persist the documented JSON schema where other commands expect it."""
    lead.set_lead("codex")
    saved = json.loads((tmp_path / "state" / "lead.json").read_text(encoding="utf-8"))
    assert saved == {"vendor": "codex"}
    assert lead.get_lead() == "codex"


def test_missing_selection_defaults_to_claude():
    """A fresh installation keeps its default lead."""
    assert lead.get_lead() == "claude"


def test_setting_an_unknown_vendor_defaults_to_claude():
    """Do not persist a lead that callers cannot use."""
    lead.set_lead("unknown")
    assert lead.get_lead() == "claude"


@pytest.mark.parametrize("contents", ['{"vendor":"unknown"}', '{broken', '[]'])
def test_invalid_saved_selection_defaults_to_claude(tmp_path, contents):
    """An invalid selection cannot introduce an unsupported vendor."""
    directory = tmp_path / "state"
    directory.mkdir()
    (directory / "lead.json").write_text(contents, encoding="utf-8")
    assert lead.get_lead() == "claude"


@pytest.mark.parametrize("vendor", ["codex", "agy"])
def test_subscription_lead_is_allowed_on_internal(tmp_path, fake_binaries, vendor):
    """Interactive launch uses the resolved executable in the selected repository."""
    repository = make_repository(tmp_path, "internal")
    plan = lead.plan_launch(vendor, repository)
    assert plan["ok"] is True
    assert plan["command"] == [fake_binaries]
    assert plan["cwd"] == str(repository.resolve())
    assert plan["env"]["FOREMANKIT_LEAD"] == vendor


def test_opencode_is_refused_on_internal(tmp_path, fake_binaries):
    """Training-capable opencode receives only normal data."""
    plan = lead.plan_launch("opencode", make_repository(tmp_path, "internal"))
    assert plan["ok"] is False
    assert "internal" in plan["reason"]


def test_opencode_is_allowed_on_normal(tmp_path, fake_binaries):
    """Public or synthetic repositories can use opencode."""
    assert lead.plan_launch("opencode", make_repository(tmp_path, "normal"))["ok"] is True


@pytest.mark.parametrize("vendor", lead.VENDORS)
def test_every_lead_is_refused_on_private(tmp_path, fake_binaries, vendor):
    """Private repositories cannot be launched through the CLI lead API."""
    assert lead.plan_launch(vendor, make_repository(tmp_path, "private"))["ok"] is False


@pytest.mark.parametrize("vendor", lead.VENDORS)
def test_every_lead_is_refused_without_a_sensitivity_marker(tmp_path, fake_binaries, vendor):
    """Undeclared repositories fail closed."""
    assert lead.plan_launch(vendor, tmp_path)["ok"] is False


@pytest.mark.parametrize("vendor", ["claude", "external"])
def test_non_cli_leads_are_refused_with_an_explanation(tmp_path, vendor):
    """These modes are controlled by the existing orchestrator interface."""
    plan = lead.plan_launch(vendor, make_repository(tmp_path, "normal"))
    assert plan["ok"] is False
    assert "not a CLI lead" in plan["reason"]


def test_missing_binary_is_refused_with_an_install_hint(tmp_path, monkeypatch):
    """A missing executable yields an actionable refusal, without launching anything."""
    monkeypatch.setattr(lead.shutil, "which", lambda name: None)
    plan = lead.plan_launch("codex", make_repository(tmp_path, "normal"))
    assert plan["ok"] is False
    assert "install codex" in plan["reason"]


def test_launch_plan_carries_only_the_lead_variable(tmp_path, fake_binaries, monkeypatch):
    """The plan is sent to the GUI: it must hold only our variable, never the parent environment (keys, tokens)."""
    monkeypatch.setenv("TEST_LEAD_SECRET", "do-not-leak")
    plan = lead.plan_launch("codex", make_repository(tmp_path, "normal"))
    assert plan["env"] == {"FOREMANKIT_LEAD": "codex"}
    assert "do-not-leak" not in str(plan)
    assert "FOREMANKIT_LEAD" not in os.environ


@pytest.mark.parametrize("vendor, arguments", [
    ("codex", ["foremankit"]),
    ("opencode", ["--global", "foremankit", "--env", "FOREMANKIT_LEAD=opencode"]),
])
def test_mcp_registration_builds_the_documented_command(fake_binaries, monkeypatch, vendor, arguments):
    """Record subprocess arguments without running any vendor CLI."""
    calls = []

    def record_run(command, **options):
        """Capture a successful registration without starting a process."""
        calls.append((command, options))
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(lead.subprocess, "run", record_run)
    result = lead.register_mcp(vendor)
    server_name = "foremankit-mcp.exe" if os.name == "nt" else "foremankit-mcp"
    server = str(Path(sys.executable).with_name(server_name))
    assert result["ok"] is True
    assert calls[0][0] == [fake_binaries, "mcp", "add", *arguments, "--", server]
    assert calls[0][1]["env"]["FOREMANKIT_LEAD"] == vendor
    assert calls[0][1]["stdin"] == subprocess.DEVNULL


def test_agy_registration_explains_the_shell_fallback():
    """Agy has no verified MCP registration format."""
    assert lead.register_mcp("agy") == {
        "ok": False, "message": "agy uses the fk shell command"}


def test_mcp_registration_refuses_a_missing_binary(monkeypatch):
    """Missing vendor executables are reported as results."""
    monkeypatch.setattr(lead.shutil, "which", lambda name: None)
    result = lead.register_mcp("codex")
    assert result["ok"] is False
    assert "install codex" in result["message"]


def test_mcp_registration_handles_a_binary_removed_after_lookup(fake_binaries, monkeypatch):
    """Report the executable race without raising to the caller."""
    def fail_run(*arguments, **options):
        """Simulate an executable disappearing between lookup and launch."""
        raise FileNotFoundError("fake executable disappeared")

    monkeypatch.setattr(lead.subprocess, "run", fail_run)
    assert lead.register_mcp("codex")["ok"] is False
