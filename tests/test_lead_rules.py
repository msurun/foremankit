"""Verify global lead instructions and ownership-safe installation.

Every filesystem operation uses a temporary home instead of vendor settings.
"""

from collections.abc import Callable
from pathlib import Path

import pytest

from foremankit import lead_rules

VENDORS = ("codex", "opencode", "agy")
FORBIDDEN_FEATURES = ("haiku", "bulk-supervisor", "opus-advisor", "task tool")


@pytest.fixture(autouse=True)
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Redirect home lookup before any rule installation can access user files."""
    monkeypatch.setattr(Path, "home", classmethod(lambda directory_type: tmp_path))


@pytest.mark.parametrize("vendor", VENDORS)
@pytest.mark.parametrize("feature", FORBIDDEN_FEATURES)
def test_render_never_mentions_unsupported_features(vendor: str, feature: str) -> None:
    """CLI rules omit features exclusive to the original lead."""
    assert feature not in lead_rules.render(vendor).lower()


def test_render_differs_for_each_vendor() -> None:
    """Every vendor receives its own lead guidance."""
    rendered = {lead_rules.render("codex"), lead_rules.render("opencode"), lead_rules.render("agy")}
    assert len(rendered) == len(VENDORS)


@pytest.mark.parametrize("command", ("agent-run", "agent-ask", "agent-plan", "agent-run-batch"))
def test_render_documents_project_scoped_delegation(command: str) -> None:
    """Each supported delegation command explicitly targets the current project."""
    assert f"fk {command} --project ." in lead_rules.render("codex")


def test_agy_uses_shell_instead_of_mcp_registration() -> None:
    """Unverified MCP configuration is never suggested for agy."""
    assert "no MCP registration is available" in lead_rules.render("agy")


@pytest.mark.parametrize("vendor", VENDORS)
def test_install_is_idempotent(vendor: str) -> None:
    """A repeated install preserves bytes and avoids rewriting the rules file."""
    path = lead_rules.install(vendor)
    original = (path.read_bytes(), path.stat().st_mtime_ns)
    assert lead_rules.install(vendor) == path
    assert (path.read_bytes(), path.stat().st_mtime_ns) == original


@pytest.mark.parametrize("vendor", ("codex", "opencode"))
def test_shared_file_keeps_other_content(vendor: str) -> None:
    """Installation wraps only owned instructions, keeping existing user text."""
    path = lead_rules.rules_path(vendor)
    path.parent.mkdir(parents=True)
    path.write_bytes(b"# Personal rules\r\nKeep this text.")
    lead_rules.install(vendor)
    assert path.read_bytes().startswith(b"# Personal rules\r\nKeep this text.\n")


@pytest.mark.parametrize("vendor", ("codex", "opencode"))
def test_uninstall_removes_only_our_block(vendor: str) -> None:
    """User text before and after the installed block survives removal exactly."""
    path = lead_rules.rules_path(vendor)
    path.parent.mkdir(parents=True)
    original = b"# Personal rules\r\nKeep this text.\n"
    path.write_bytes(original)
    lead_rules.install(vendor)
    path.write_bytes(path.read_bytes() + b"Later user instructions\r\n")
    assert lead_rules.uninstall(vendor)
    assert path.read_bytes() == original + b"Later user instructions\r\n"


def test_uninstall_removes_the_owned_agy_file() -> None:
    """agy has a dedicated file that can be removed in full."""
    path = lead_rules.install("agy")
    assert lead_rules.uninstall("agy")
    assert not path.exists()


@pytest.mark.parametrize("vendor", VENDORS)
def test_uninstall_returns_false_when_nothing_is_installed(vendor: str) -> None:
    """Missing installations are harmless and reported as unchanged."""
    assert not lead_rules.uninstall(vendor)


@pytest.mark.parametrize("vendor", ("codex", "opencode"))
def test_uninstall_keeps_an_unmarked_shared_file(vendor: str) -> None:
    """A vendor file without our markers belongs entirely to the user."""
    path = lead_rules.rules_path(vendor)
    path.parent.mkdir(parents=True)
    path.write_text("User rules", encoding="utf-8")
    assert not lead_rules.uninstall(vendor)
    assert path.read_text(encoding="utf-8") == "User rules"


@pytest.mark.parametrize("vendor, relative_path", (
    ("codex", Path(".codex/AGENTS.md")),
    ("opencode", Path(".config/opencode/AGENTS.md")),
    ("agy", Path(".gemini/config/rules/foremankit-lead.md")),
))
def test_paths_honour_the_current_home(tmp_path: Path, vendor: str, relative_path: Path) -> None:
    """Home is resolved at call time rather than captured during import."""
    assert lead_rules.rules_path(vendor) == tmp_path / relative_path


@pytest.mark.parametrize("operation", (lead_rules.render, lead_rules.rules_path,
                                       lead_rules.install, lead_rules.uninstall))
def test_unknown_vendors_raise_a_helpful_error(operation: Callable[[str], object]) -> None:
    """Unsupported leads fail before writing any files."""
    with pytest.raises(ValueError, match="choose codex, agy or opencode"):
        operation("unknown")


@pytest.mark.parametrize("operation", (lead_rules.install, lead_rules.uninstall))
def test_incomplete_markers_are_rejected_without_changing_user_content(
    operation: Callable[[str], object],
) -> None:
    """Ambiguous ownership fails loudly instead of deleting user instructions."""
    path = lead_rules.rules_path("codex")
    path.parent.mkdir(parents=True)
    original = lead_rules.BEGIN_MARKER + "\nUser content"
    path.write_text(original, encoding="utf-8")
    with pytest.raises(ValueError, match="repair the marked block"):
        operation("codex")
    assert path.read_text(encoding="utf-8") == original


def test_install_refreshes_only_the_existing_block(monkeypatch: pytest.MonkeyPatch) -> None:
    """Rule updates replace the existing block without moving surrounding text."""
    path = lead_rules.install("codex")
    path.write_text("Before\n" + path.read_text(encoding="utf-8") + "After", encoding="utf-8")
    monkeypatch.setattr(lead_rules, "render", lambda vendor: "Updated rules\n")
    lead_rules.install("codex")
    expected = f"Before\n\n{lead_rules.BEGIN_MARKER}\nUpdated rules\n"
    assert path.read_text(encoding="utf-8") == expected + lead_rules.END_MARKER + "\nAfter"


@pytest.mark.parametrize("vendor, ceiling", (
    ("codex", "internal by default"), ("agy", "internal by default"),
    ("opencode", "normal only"),
))
def test_render_states_the_vendor_sensitivity_ceiling(vendor: str, ceiling: str) -> None:
    """Each lead is told its own maximum data sensitivity."""
    assert f"sensitivity ceiling is {ceiling}; private is never allowed" in lead_rules.render(vendor)
