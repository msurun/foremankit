"""Select and launch the CLI that leads a ForemanKit session.
Keep persisted selection separate from repository privacy and executable checks.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from foremankit.agent_runner import resolve_binary
from foremankit.config import load_config, state_dir
from foremankit.upstream import allowed, repo_sensitivity

VENDORS = ("claude", "external", "codex", "agy", "opencode")
CLI_VENDORS = ("codex", "agy", "opencode")
DEFAULT_LEAD = "claude"
LEAD_FILE = "lead.json"
LEAD_ENV = "FOREMANKIT_LEAD"
MCP_NAME = "foremankit"
MCP_TIMEOUT_S = 30


def _settings(vendor: str, configuration: dict[str, Any]) -> dict[str, Any]:
    return configuration.get("routing", {}).get("agent_run", {}).get(vendor) or {}


def ceiling(vendor: str) -> str:
    """Return the configured privacy ceiling, capped at internal for CLI leads."""
    if vendor in ("claude", "external"):
        return "private"
    if vendor == "opencode":
        return "normal"
    if vendor not in CLI_VENDORS:
        raise ValueError(f"Unknown lead {vendor!r}; choose one of {VENDORS}.")
    configured = _settings(vendor, load_config()).get("max_sensitivity", "internal")
    # A configuration must never widen the contract's prohibition on private data.
    return configured if configured in ("normal", "internal") else "internal"


def get_lead() -> str:
    """Return the persisted vendor; absent, invalid or unknown selections use Claude."""
    try:
        saved = json.loads((state_dir() / LEAD_FILE).read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, UnicodeError):
        return DEFAULT_LEAD
    vendor = saved.get("vendor") if isinstance(saved, dict) else None
    return vendor if vendor in VENDORS else DEFAULT_LEAD


def set_lead(vendor: str) -> None:
    """Persist a selection, replacing unknown vendor names with the default."""
    selection = vendor if vendor in VENDORS else DEFAULT_LEAD
    directory = state_dir()
    directory.mkdir(parents=True, exist_ok=True)
    (directory / LEAD_FILE).write_text(json.dumps({"vendor": selection}), encoding="utf-8")


def _find_binary(vendor: str) -> str | None:
    configuration = load_config()
    settings = _settings(vendor, configuration)
    if vendor == "agy":
        settings = configuration.get("providers", {}).get("agy") or {}
    pattern = str(settings.get("binary") or vendor)
    return shutil.which(resolve_binary(pattern))


def _launch_reason(vendor: str, directory: Path) -> str:
    if vendor not in CLI_VENDORS:
        return f"{vendor!r} is not a CLI lead; choose codex, agy or opencode."
    level = repo_sensitivity(directory)
    limit = ceiling(vendor)
    if level == "private" or not allowed(limit, level):
        return (f"Lead {vendor!r} allows sensitivity up to {limit!r}, but this repository is "
                f"{level!r}. Check .foremankit/sensitivity or choose an eligible lead.")
    return ""


def plan_launch(vendor: str, cwd: Path | str) -> dict[str, Any]:
    """Plan an interactive CLI launch without running it; explain any refusal."""
    directory = Path(cwd).resolve()
    result = {"ok": False, "command": [], "cwd": str(directory),
              "env": {LEAD_ENV: vendor}, "reason": ""}   # only OUR variable: the plan goes to the GUI, never echo the process environment
    reason = _launch_reason(vendor, directory)
    if reason:
        return {**result, "reason": reason}
    binary = _find_binary(vendor)
    if not binary:
        return {**result, "reason": _missing_binary_hint(vendor)}
    return {**result, "ok": True, "command": [binary]}


def _missing_binary_hint(vendor: str) -> str:
    setting = "providers.agy.binary" if vendor == "agy" else f"agent_run.{vendor}.binary"
    return f"{vendor} binary not found; install {vendor}, add it to PATH or configure {setting}."


def _mcp_command(vendor: str, binary: str) -> list[str]:
    # Use the console script beside this Python, avoiding cwd-based module shadowing.
    server = Path(sys.executable).with_name(
        "foremankit-mcp.exe" if os.name == "nt" else "foremankit-mcp")
    options = ["--global", MCP_NAME, "--env", f"{LEAD_ENV}={vendor}"]
    arguments = options if vendor == "opencode" else [MCP_NAME]
    return [binary, "mcp", "add", *arguments, "--", str(server)]


def register_mcp(vendor: str) -> dict[str, Any]:
    """Register ForemanKit through the vendor CLI, returning actionable failures."""
    if vendor == "agy":
        return {"ok": False, "message": "agy uses the fk shell command"}
    if vendor not in ("codex", "opencode"):
        return {"ok": False, "message": f"{vendor!r} does not support CLI lead MCP registration."}
    binary = _find_binary(vendor)
    if not binary:
        return {"ok": False, "message": _missing_binary_hint(vendor)}
    return _run_registration(vendor, _mcp_command(vendor, binary))


def _run_registration(vendor: str, command: list[str]) -> dict[str, Any]:
    try:
        completed = subprocess.run(
            command, stdin=subprocess.DEVNULL, capture_output=True, text=True,
            check=False, timeout=MCP_TIMEOUT_S, env={**os.environ, LEAD_ENV: vendor})
    except (OSError, subprocess.TimeoutExpired) as error:
        return {"ok": False, "message": f"Cannot register MCP for {vendor}: {error}. Retry setup."}
    if completed.returncode:
        detail = completed.stderr or completed.stdout or f"exit {completed.returncode}"
        return {"ok": False, "message": f"MCP registration failed: {detail.strip()}"}
    return {"ok": True, "message": f"Registered {MCP_NAME} MCP for {vendor}."}
