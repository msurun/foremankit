"""Exercise opt-in lead setup inside a temporary home.
Fake binaries and subprocesses keep every test away from installed vendor CLIs.
"""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import install
from foremankit import lead, lead_rules


@pytest.fixture
def sandbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Redirect home, installer state and every vendor subprocess to test doubles."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(install, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(install, "CLAUDE_HOME", tmp_path / ".claude")
    monkeypatch.setattr(lead, "_find_binary", lambda vendor: f"fake-{vendor}")
    monkeypatch.setattr(lead.subprocess, "run", Mock(return_value=SimpleNamespace(
        returncode=0, stdout="", stderr="")))
    return tmp_path


def test_lead_rules_require_explicit_opt_in(sandbox: Path) -> None:
    """A default invocation creates no lead files or ownership records."""
    install.Installer(False).install_lead_rules(False)
    assert list(sandbox.iterdir()) == []
    assert not install.build_parser().parse_args([]).lead_rules


def test_opt_in_installs_every_available_vendor(sandbox: Path) -> None:
    """All three vendors receive rules and only the supported pair receives MCP."""
    install.Installer(False).install_lead_rules(True)
    assert lead_rules.BEGIN_MARKER in lead_rules.rules_path("codex").read_text()
    assert lead_rules.BEGIN_MARKER in lead_rules.rules_path("opencode").read_text()
    assert "fk shell command" in lead_rules.rules_path("agy").read_text()
    assert install.Installer(False)._lead_record()["mcp"] == ["codex", "opencode"]
    assert lead.subprocess.run.call_count == 2


def test_missing_binaries_are_skipped(sandbox: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Unavailable vendors receive neither rules nor subprocess calls."""
    monkeypatch.setattr(lead, "_find_binary", lambda vendor: None)
    install.Installer(False).install_lead_rules(True)
    assert list(sandbox.iterdir()) == []
    lead.subprocess.run.assert_not_called()


def test_dry_run_changes_nothing(sandbox: Path) -> None:
    """Dry setup and removal never write files or run vendor commands."""
    installer = install.Installer(True)
    installer.install_lead_rules(True)
    installer.remove_lead_rules()
    assert list(sandbox.iterdir()) == []
    lead.subprocess.run.assert_not_called()


def test_repeated_install_registers_mcp_only_once(sandbox: Path) -> None:
    """Recorded successful additions make repeated setup idempotent."""
    installer = install.Installer(False)
    installer.install_lead_rules(True)
    original = lead_rules.rules_path("codex").read_bytes()
    installer.install_lead_rules(True)
    assert lead_rules.rules_path("codex").read_bytes() == original
    assert lead.subprocess.run.call_count == 2


def test_uninstall_preserves_shared_rules_and_other_mcp_entries(sandbox: Path) -> None:
    """Uninstall removes owned integrations and preserves existing user configuration."""
    rules = lead_rules.rules_path("codex")
    rules.parent.mkdir(parents=True)
    rules.write_text("My instructions\n", encoding="utf-8")
    configuration = rules.parent / "config.toml"
    original = '[mcp_servers.foremankit]\ncommand = "user-server"\n'
    configuration.write_text(original, encoding="utf-8")
    installer = install.Installer(False)
    installer.install_lead_rules(True)
    installer.remove_lead_rules()
    assert rules.read_text(encoding="utf-8") == "My instructions\n"
    assert configuration.read_text(encoding="utf-8") == original
    assert not lead_rules.rules_path("agy").exists()
    assert not (install.STATE_DIR / install.LEAD_MARKER).exists()


def test_failed_registration_is_not_claimed(sandbox: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Failed registration stays visible without claiming a user MCP entry."""
    monkeypatch.setattr(lead, "register_mcp", lambda vendor: {"ok": False, "message": "retry"})
    install.Installer(False).install_lead_rules(True)
    assert install.Installer(False)._lead_record()["mcp"] == []


def test_status_reads_rules_without_running_clis(sandbox: Path) -> None:
    """Status detects the owned block without modifying files or invoking CLIs."""
    lead_rules.install("codex")
    assert install.Installer(False).lead_features()["codex lead rules"]
    lead.subprocess.run.assert_not_called()


def test_existing_opencode_mcp_is_never_claimed(sandbox: Path) -> None:
    """An existing global server remains owned by the user across setup and removal."""
    configuration = sandbox / ".config/opencode/opencode.json"
    configuration.parent.mkdir(parents=True)
    original = '{"mcp": {"foremankit": {"command": ["user-server"]}, "other": {}}}'
    configuration.write_text(original, encoding="utf-8")
    installer = install.Installer(False)
    installer.install_lead_rules(True)
    assert installer._lead_record()["mcp"] == ["codex"]
    installer.remove_lead_rules()
    assert configuration.read_text(encoding="utf-8") == original


def test_failed_removal_keeps_ownership_for_retry(
    sandbox: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A CLI error retains the record so a later uninstall can finish the cleanup."""
    installer = install.Installer(False)
    installer.install_lead_rules(True)
    monkeypatch.setattr(installer, "run", lambda command, check: SimpleNamespace(
        returncode=1, stderr="try again"))
    installer.remove_lead_rules()
    assert installer._lead_record()["mcp"] == ["codex", "opencode"]
