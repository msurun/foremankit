#!/usr/bin/env python3
"""Idempotent installer for foremankit.

  python install.py --dry-run     # show every action/command, change nothing
  python install.py               # venv + package + Claude Code agents/rules/MCP registration
  python install.py --agent-run   # optional fk wrappers + worker permissions, never merge
  python install.py --local-orchestrator   # also: Claude Code plugin -> gateway -> local LLM (VS Code settings + gateway autostart at logon)
  python install.py --uninstall   # remove what foremankit added (agents, rules block, hooks, MCP); files that
                                  # existed before the first install come back, files it created go away
  python install.py --restore-original   # exact bytes of CLAUDE.md, settings.json and the agent files
                                         # as they were before the first install (legacy: earliest backup)

Only touches: ./.venv, ~/.claude/agents/{opus-advisor,delegator,delegator-deepseek,bulk-supervisor,bulk-supervisor-deepseek}.md, the foremankit block in
~/.claude/CLAUDE.md, the notify hook entries in ~/.claude/settings.json, and the user-scope MCP entry
"foremankit". With --local-orchestrator also the VS Code user settings.json / tasks.json. Every modified file is
backed up first. With --agent-run also ~/.local/bin/{fk,fk.cmd} and worker permissions.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import venv
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CLAUDE_HOME = Path.home() / ".claude"
BEGIN, END = "<!-- BEGIN foremankit -->", "<!-- END foremankit -->"
AGENTS = ("opus-advisor.md", "delegator.md", "delegator-deepseek.md", "bulk-supervisor.md", "bulk-supervisor-deepseek.md")
MCP_NAME = "foremankit"
KEYS = ("DEEPSEEK_API_KEY", "GEMINI_API_KEY", "GROQ_API_KEY", "OPENROUTER_API_KEY",
        "MISTRAL_API_KEY", "CEREBRAS_API_KEY", "LLAMACPP_URL", "OLLAMA_LOCAL_URL",
        "LLM_REMOTE_LAN_URL")
HOOK_TOOL = "mcp__foremankit__delegate"
HOOK_MARK = "notify_delegate.py"
SESSION_HOOK_MARK = "session_length_reminder.py"   # UserPromptSubmit: one reminder when the transcript gets very long
NUDGE_HOOK_MARK = "delegation_nudge.py"             # UserPromptSubmit + PostToolUse(Write|Edit|Bash): delegation counter, silent when delegation is off
NUDGE_TOOLS = "Write|Edit|Bash"                     # the tools whose output the counter measures
GUARD_HOOK_MARK = "orchestrator_guard.py"           # PreToolUse on every tool: keeps sensitive data from an external orchestrator (silent in claude/local mode)
GUARD_SCRIPTS = (("guard_git.py", "Bash|PowerShell"), ("guard_destructive.py", "Bash|PowerShell"),
                ("guard_config.py", "Write|Edit|MultiEdit|NotebookEdit"))   # PreToolUse: commit gate, destructive commands, protected configs
CHECKPOINT_HOOK_MARK = "auto_checkpoint.py"         # PostToolUse on delegate: auto-checkpoint after agent tasks
NIGHT_HOOK_MARK = "night_continue.py"               # Stop: keeps an unattended night run going
GATEWAY_ENV = "ANTHROPIC_BASE_URL", "ANTHROPIC_CUSTOM_MODEL_OPTION", "ANTHROPIC_CUSTOM_MODEL_OPTION_NAME"
PICKER_SLOTS = ("SONNET", "HAIKU", "OPUS", "FABLE")   # the native Claude Code picker slots that orchestrator.yaml `picker:` may re-point
SLOT_ENV = tuple(f"ANTHROPIC_DEFAULT_{slot}_MODEL{suffix}" for slot in PICKER_SLOTS for suffix in ("", "_NAME"))
PICKER_NAME = "ForemanKit (local / DeepSeek / Gemini)"
TASK_ROUTER, TASK_SERVER = "ForemanKit: router 8081", "ForemanKit: llama-server 8080"   # VS Code tasks of earlier installs
LOGON_TASK = "ForemanKit router"          # Windows Task Scheduler entry that starts the gateway at logon (replaces the VS Code task)
EXTENSIONS_DIR_ENV = "FOREMANKIT_VSCODE_EXTENSIONS"   # tests point it at a tmp folder: the real extensions folder stays untouched
SCHEDULER_OFF_ENV = "FOREMANKIT_NO_SCHEDULER"   # tests set it: Task Scheduler calls become an in-memory flag
_fake_scheduler = {"registered": False}
REVIVE_MINUTES = 5                        # a stopped gateway cuts Claude Code off from Anthropic: bring it back quickly
LOGON_DELAY = "PT30S"                     # give OneDrive and the network time to come up
REFERENCE_NAME = "foremankit-reference.md"   # long rules read on demand; the CLAUDE.md block only points to it
STAMP = datetime.now().strftime("%Y%m%d-%H%M%S")
# STATE_DIR holds the "before" picture of every file the installer touches, so --uninstall can put the
# user's files back exactly as they were. TRACKED lists those files, relative to CLAUDE_HOME; the
# forward slashes are part of the snapshot keys and of the copied layout under STATE_DIR/"files".
STATE_DIR = Path.home() / ".config" / "foremankit" / "install-state"
TRACKED = ("CLAUDE.md", "settings.json", "agents/opus-advisor.md", "agents/delegator.md", "agents/bulk-supervisor.md",
           REFERENCE_NAME)
# Runtime leftovers of the gateway: its context counter sits next to the install snapshot, its logs in the temp
# folder (llama/Start-Router.ps1 writes router.log and router.err there). --purge deletes them; TEMP_DIR is a
# constant so that tests never touch the real temp folder.
TEMP_DIR = Path(tempfile.gettempdir())
GATEWAY_RUNTIME_FILES = ("gateway_context.json", "local_role", "orchestrator_target.json", "workers.json", "pairing.json", "gateway_live.json")
GATEWAY_LOG_FILES = ("router.log", "router.err", "llama-server.log", "llama-server.log.err")


# Extra tracked files outside ~/.claude: keys starting with "vscode/" resolve under the VS Code
# user folder instead of CLAUDE_HOME, so the same snapshot machinery covers both tools.
AGENT_RUN_TRACKED = ("bin/fk.cmd", "bin/fk")
AGENT_RUN_COMMANDS = ("agent-ask", "agent-ask-batch", "agent-review", "agent-plan",
                      "agent-run", "agent-run-batch", "agent-autopilot")
READ_ONLY_COMMANDS = ("status", "models", "stats", "check", "nodes", "sessions")
HELP_COMMANDS = AGENT_RUN_COMMANDS + READ_ONLY_COMMANDS + (
    "profile", "orchestrator", "delegation", "supervisor", "supervise", "llm",
    "review", "regress", "kaggle", "delegate",
)
LEAD_MARKER = "lead-added.json"
LEAD_MCP_VENDORS = ("codex", "opencode")
PERMISSIONS_MARKER = "permissions-added.json"


def foremankit_permission_rules() -> tuple[str, ...]:
    """Return the complete allowlist, excluding unsafe executable paths and merge commands."""
    executable = ROOT / ".venv" / ("Scripts/foremankit.exe" if os.name == "nt"
                                  else "bin/foremankit")
    direct = executable.as_posix()
    # Prefix permissions cannot reliably match shell quoting around paths containing spaces.
    executables = ("fk", direct) if not any(char.isspace() for char in direct) else ("fk",)
    commands = AGENT_RUN_COMMANDS + READ_ONLY_COMMANDS
    rules = ["mcp__foremankit__delegate", "mcp__foremankit__router_status"]
    for shell in ("Bash", "PowerShell"):
        for program in executables:
            rules.extend(f"{shell}({program} {command}:*)" for command in commands)
            rules.append(f"{shell}({program} --help)")
            rules.extend(f"{shell}({program} {command} --help)" for command in HELP_COMMANDS)
    return tuple(rules)


WRAPPER_MODE = 0o755  # POSIX owner can update the wrapper; everyone can execute it.

VSCODE_TRACKED = ("vscode/settings.json", "vscode/tasks.json")


# Command-line markers of processes foremankit starts (gateway, llama-server, their launchers).
# Matched against the whole command line, lower-cased, so a process of another tool is not killed.
FOREMANKIT_PROCESS_MARKERS = ("gateway", "llama-server", "start-orchestrator",
                            "Start-Router", "orchestrator")
# A marker counts only as a whole word of the command line: the text before and after it must be a
# space, quote, slash, dot, hyphen or the end of the line. "gateway" then matches "foremankit-gateway"
# but not "gatewayx" or "test_gateway.py" (underscore is not an edge, so that name is not a gateway).
WORD_EDGE = r"""[\s"'/.\-]"""
# Test runs are never foremankit processes, even when they point at a file under this repository.
TEST_RUNNER_WORD = "pytest"

# Marker file recording that the installer ADDED task.allowAutomaticTasks (rather than the user).
AUTO_TASKS_KEY = "task.allowAutomaticTasks"
AUTO_TASKS_MARKER = "vscode-added.json"


def has_whole_word(normalised: str, word: str) -> bool:
    """True when `word` occurs in `normalised` with a WORD_EDGE character (or line end) on both sides."""
    pattern = rf"(?:^|(?<={WORD_EDGE})){re.escape(word)}(?={WORD_EDGE}|$)"
    return re.search(pattern, normalised) is not None


def select_foremankit_processes(rows: list[tuple[int, str]], root: Path,
                              own_pid: int) -> list[tuple[int, str]]:
    """Return the (pid, command line) rows started from `root`, excluding own_pid and test runs.

    A row matches when its command line, with backslashes normalised to forward slashes and
    lower-cased, contains `root` (same normalisation) AND one of FOREMANKIT_PROCESS_MARKERS as a
    whole word (see WORD_EDGE). A line that mentions pytest is a test run and never matches.
    Pure: no process is touched, so it is easy to test.
    """
    wanted_root = str(root).replace("\\", "/").lower()
    markers = tuple(marker.lower() for marker in FOREMANKIT_PROCESS_MARKERS)
    kept = []
    for pid, command in rows:
        normalised = command.replace("\\", "/").lower()
        if pid == own_pid or TEST_RUNNER_WORD in normalised:
            continue
        if wanted_root in normalised and any(has_whole_word(normalised, marker) for marker in markers):
            kept.append((pid, command))
    return kept


def list_processes() -> list[tuple[int, str]]:
    """Return (pid, full command line) for every process, or [] when listing fails.

    Both systems print one `<pid> <command line>` per line: `ps -eo pid=,args=` on POSIX and a
    PowerShell Get-CimInstance query on Windows (a space is used, not a tab, because a tab inside
    single quotes is not an escape in PowerShell). A line that does not parse is skipped.
    """
    if os.name == "nt":
        query = "Get-CimInstance Win32_Process | ForEach-Object { '{0} {1}' -f $_.ProcessId, $_.CommandLine }"
        cmd = ["powershell", "-NoProfile", "-Command", query]
    else:
        cmd = ["ps", "-eo", "pid=,args="]
    try:
        done = subprocess.run(cmd, check=False, text=True, capture_output=True)
    except OSError:
        return []
    if done.returncode != 0:
        return []
    rows = (line.strip().split(None, 1) for line in done.stdout.splitlines())
    return [(int(parts[0]), parts[1]) for parts in rows if len(parts) == 2 and parts[0].isdigit()]


# Legacy names of the previous "agentkit" installation. A machine that still carries them is
# migrated by the new installer: the config folder is moved, the old rules block is stripped and
# the old VS Code tasks are dropped. Values are read at call time where the tests monkeypatch them.
LEGACY_BEGIN, LEGACY_END = "<!-- BEGIN agentkit -->", "<!-- END agentkit -->"
LEGACY_CONFIG_DIR = Path.home() / ".config" / "agentkit"
LEGACY_TASK_LABELS = ("AgentKit: router 8081", "AgentKit: llama-server 8080")
LEGACY_BACKUP_MARK = ".bak-agentkit-"
LEGACY_MCP_NAME = "agentkit"


def find_claude() -> str | None:
    """The `claude` CLI: on PATH, else the newest binary bundled with the VS Code extension (it is usually not on PATH)."""
    on_path = shutil.which("claude")
    if on_path:
        return on_path
    name = "claude.exe" if os.name == "nt" else "claude"
    bundled = sorted((Path.home() / ".vscode" / "extensions").glob(f"anthropic.claude-code-*/resources/native-binary/{name}"))
    return str(bundled[-1]) if bundled else None


def picker_env(picker: dict) -> dict:
    """Claude Code env for the picker: each native slot re-pointed to its routed id, and the custom entry's name."""
    env = {}
    for slot, entry in picker.items():
        if slot == "custom":
            env["ANTHROPIC_CUSTOM_MODEL_OPTION_NAME"] = entry["name"]
        else:
            env[f"ANTHROPIC_DEFAULT_{slot}_MODEL"] = entry["model"]
            env[f"ANTHROPIC_DEFAULT_{slot}_MODEL_NAME"] = entry["name"]
    return env


from foremankit.picker_guard import (  # Shared with the gateway picker guard.
    merged_claude_settings,
    model_picker_block,
)


def picker_settings(cfg: dict) -> tuple[str, dict]:
    """Model id of the picker's custom entry and the picker env, from orchestrator.yaml `picker:` (env empty if absent)."""
    picker = cfg.get("picker") or {}
    model_id = (picker.get("custom") or {}).get("model") or (cfg.get("local_models") or ["claude-sonnet-5"])[0]
    return model_id, picker_env(picker)


def _hook_command(py: Path, script_name: str) -> str:
    """Shell command that runs one of our hook scripts with the Python interpreter `py`."""
    script = (ROOT / "hooks" / script_name).as_posix()
    return f'"{py.as_posix()}" "{script}"'


def _tool_entry(command: str) -> dict:
    """A hook entry that fires for the delegate tool (matcher HOOK_TOOL)."""
    return {"matcher": HOOK_TOOL, "hooks": [{"type": "command", "command": command}]}


def _without_marked(entries: list, mark: str) -> list:
    """Remove marked commands while preserving other hooks and their entry metadata."""
    kept = []
    for entry in entries:
        remaining_hooks = [hook for hook in entry.get("hooks", [])
                           if mark not in hook.get("command", "")]
        if remaining_hooks or not entry.get("hooks"):
            kept.append({**entry, "hooks": remaining_hooks})
    return kept


def _store_event(hooks: dict, event: str, kept: list) -> None:
    """Write the entries back under `event`; an empty list drops the key so settings.json stays clean."""
    if kept:
        hooks[event] = kept
    else:
        hooks.pop(event, None)


def _update_event(hooks: dict, event: str, mark: str, entry: dict | None) -> None:
    """Replace our old entries under `event` (matched by `mark`) with `entry`; None only removes them."""
    kept = _without_marked(hooks.get(event, []), mark)
    if entry is not None:
        kept.append(entry)
    _store_event(hooks, event, kept)


def _apply_notify(hooks: dict, py: Path, remove: bool) -> None:
    """Notify hook: PreToolUse and PostToolUse on the delegate tool."""
    command = _hook_command(py, "notify_delegate.py")
    for event in ("PreToolUse", "PostToolUse"):
        _update_event(hooks, event, HOOK_MARK, None if remove else _tool_entry(command))


def _apply_session(hooks: dict, py: Path, remove: bool) -> None:
    """Session-length reminder: UserPromptSubmit, no matcher."""
    command = _hook_command(py, "session_length_reminder.py")
    entry = {"hooks": [{"type": "command", "command": command}]}
    _update_event(hooks, "UserPromptSubmit", SESSION_HOOK_MARK, None if remove else entry)


def _apply_checkpoint(hooks: dict, py: Path, remove: bool) -> None:
    """Auto-checkpoint: PostToolUse on the delegate tool, writes .agent-out/checkpoint-<time>.md."""
    command = _hook_command(py, "auto_checkpoint.py")
    _update_event(hooks, "PostToolUse", CHECKPOINT_HOOK_MARK, None if remove else _tool_entry(command))


def _apply_nudge(hooks: dict, py: Path, remove: bool) -> None:
    """Delegation counter: UserPromptSubmit, and PostToolUse on the tools whose output it measures."""
    command = _hook_command(py, "delegation_nudge.py")
    for event, matcher in (("UserPromptSubmit", None), ("PostToolUse", NUDGE_TOOLS)):
        entry = {"hooks": [{"type": "command", "command": command}]}
        if matcher:
            entry = {"matcher": matcher, **entry}
        _update_event(hooks, event, NUDGE_HOOK_MARK, None if remove else entry)


def _apply_night(hooks: dict, py: Path, remove: bool) -> None:
    """Night-run continuer: Stop, no matcher."""
    entry = {"hooks": [{"type": "command", "command": _hook_command(py, "night_continue.py")}]}
    _update_event(hooks, "Stop", NIGHT_HOOK_MARK, None if remove else entry)


def _apply_guard(hooks: dict, py: Path, remove: bool) -> None:
    """Orchestrator guard: PreToolUse on every tool; it only acts while Gemini/DeepSeek orchestrate Claude Code."""
    entry = {"hooks": [{"type": "command", "command": _hook_command(py, "orchestrator_guard.py")}]}
    _update_event(hooks, "PreToolUse", GUARD_HOOK_MARK, None if remove else entry)


def _apply_guards(hooks: dict, py: Path, remove: bool) -> None:
    """Guard hooks: block hook bypasses and secrets in commits, destructive commands and edits of protected configs."""
    for script, matcher in GUARD_SCRIPTS:
        entry = {"matcher": matcher, "hooks": [{"type": "command", "command": _hook_command(py, script)}]}
        _update_event(hooks, "PreToolUse", script, None if remove else entry)


def _apply_hooks(hooks: dict, py: Path, remove: bool, only: str | None) -> None:
    """Add or remove, in `hooks`, every hook group that `only` selects (None selects all of them)."""
    groups = (("notify", _apply_notify), ("session", _apply_session),
              ("checkpoint", _apply_checkpoint), ("nudge", _apply_nudge), ("guard", _apply_guard),
              ("guards", _apply_guards), ("night", _apply_night))
    for name, apply in groups:
        if only in (None, name):
            apply(hooks, py, remove)


def free_backup_path(path: Path) -> Path:
    """Return a backup name next to `path` that no file uses yet.

    STAMP is fixed for the whole run, so a second backup of the same file would reuse the first
    name. Such a name gets `-2`, `-3`... appended, which keeps every earlier copy intact.
    """
    base = f"{path.name}.bak-foremankit-{STAMP}"
    candidate = path.with_name(base)
    number = 2
    while candidate.exists():
        candidate = path.with_name(f"{base}-{number}")
        number += 1
    return candidate


class Installer:
    """Runs the install steps, or only reports them when `dry` is set."""

    def __init__(self, dry: bool):
        self.dry = dry

    def say(self, msg: str) -> None:
        """Print one line of progress, marked as a dry run when nothing is changed."""
        print(("[dry-run] " if self.dry else "") + msg)

    def run(self, cmd: list[str], check: bool = True) -> subprocess.CompletedProcess | None:
        """Run an external command and capture its output; skipped (returns None) in dry-run mode."""
        self.say("$ " + subprocess.list2cmdline(cmd))
        if self.dry:
            return None
        return subprocess.run(cmd, check=check, text=True, capture_output=True)

    def backup(self, path: Path) -> None:
        """Copy an existing file to a free backup name before it is overwritten."""
        if path.exists():
            dst = free_backup_path(path)
            self.say(f"backup {path} -> {dst.name}")
            if not self.dry:
                shutil.copy2(path, dst)

    def write(self, path: Path, text: str, newline: str | None = None) -> None:
        """Write `text` to `path`, backing up the old file first; skipped when the content is unchanged."""
        if path.exists() and path.read_text(encoding="utf-8") == text:
            self.say(f"unchanged {path}")
            return
        self.backup(path)
        self.say(f"write {path}")
        if not self.dry:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8", newline=newline)

    SNAPSHOT_FILE = "snapshot.json"
    SNAPSHOT_FILES_DIR = "files"
    BACKUP_MARK = ".bak-foremankit-"
    BLANK_WHEN_EMPTY = ("CLAUDE.md", "settings.json")   # settings.json counts as blank when it is {}

    def _snapshot_record(self) -> Path:
        """Return the path of snapshot.json inside the current STATE_DIR."""
        return STATE_DIR / self.SNAPSHOT_FILE

    def take_snapshot(self, extra: tuple[str, ...] = ()) -> None:
        """Record which tracked files exist and copy them aside, once per key.

        `extra` adds keys that are only relevant to some install modes (for example the VS Code
        files). An already recorded key is never overwritten, so a re-run cannot lose the original
        bytes; a key seen for the first time is appended to the existing record. Does nothing in
        dry-run mode.
        """
        keys = tuple(TRACKED) + tuple(extra)
        record = self._snapshot_record()
        if self.dry:
            self.say(f"would snapshot {len(keys)} tracked files into {STATE_DIR}")
            return
        if record.exists():
            self._extend_snapshot(record, keys)
            return
        existed = self._copy_tracked_files(keys, {})
        self._write_snapshot_record(record, existed)

    def _copy_tracked_files(self, keys: tuple[str, ...], existed: dict[str, bool]) -> dict[str, bool]:
        """Copy every key that exists into STATE_DIR/"files" and return the extended flags."""
        for key in keys:
            source = self.tracked_path(key)
            existed[key] = source.exists()
            if source.exists():
                copy = STATE_DIR / self.SNAPSHOT_FILES_DIR / key
                copy.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, copy)
                self.say(f"snapshot {source} -> {copy}")
        return existed

    def _write_snapshot_record(self, record: Path, existed: dict[str, bool]) -> None:
        """Write snapshot.json with the existence flags of every tracked key."""
        record.parent.mkdir(parents=True, exist_ok=True)
        data = {"taken": datetime.now().isoformat(timespec="seconds"), "existed": existed}
        record.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    def _extend_snapshot(self, record: Path, keys: tuple[str, ...]) -> None:
        """Add keys that the record does not know yet; recorded keys keep their flags and bytes."""
        snapshot = json.loads(record.read_text(encoding="utf-8"))
        missing = tuple(key for key in keys if key not in snapshot["existed"])
        if not missing:
            self.say(f"snapshot already covers {len(keys)} tracked files: {record}")
            return
        snapshot["existed"] = self._copy_tracked_files(missing, snapshot["existed"])
        self._write_snapshot_record(record, snapshot["existed"])

    def _earliest_backup(self, key: str) -> Path | None:
        """Return the oldest backup next to the live file, or None.

        Both marks are considered, then sorted together by name: the stamp is ``%Y%m%d-%H%M%S``, so
        sorting the names sorts them by time and a pre-rename ``.bak-agentkit-*`` file is found too.
        """
        name = Path(key).name
        parent = self.tracked_path(key).parent
        marks = (self.BACKUP_MARK, LEGACY_BACKUP_MARK)
        backups = [found for mark in marks for found in parent.glob(f"{name}{mark}*")]
        return min(backups) if backups else None

    def _restore_one(self, key: str, existed: bool, snapshot_bytes: bytes | None) -> None:
        """Put one tracked file back to the snapshot state, or delete it if it did not exist before."""
        target = self.tracked_path(key)
        if existed and snapshot_bytes is None:
            self.say(f"skip restore {target}: snapshot copy missing; recover it in {STATE_DIR}")
            return
        if not existed:
            if target.exists():
                self.backup(target)
                self.say(f"remove {target} (did not exist before foremankit)")
                if not self.dry:
                    target.unlink()
            return
        if not target.exists() or target.read_bytes() != snapshot_bytes:
            self.backup(target)
            self.say(f"restore {target} from snapshot")
            if not self.dry:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(snapshot_bytes)

    def restore_tracked(self, key: str) -> None:
        """Bring back ONE tracked file that existed before the installation (no-op otherwise)."""
        record = self._snapshot_record()
        if not record.exists():
            return
        if json.loads(record.read_text(encoding="utf-8"))["existed"].get(key):
            copy = STATE_DIR / self.SNAPSHOT_FILES_DIR / key
            self._restore_one(key, True, copy.read_bytes())

    def restore_original(self) -> None:
        """Undo the file changes: rewrite the snapshot bytes, or fall back to the earliest backup.

        With a snapshot every TRACKED file is restored byte for byte. Without one (a legacy install)
        the oldest `*.bak-foremankit-*` file next to the target is used; a file with neither snapshot nor
        backup is left untouched.
        """
        self.remove_agent_run()
        self.restore_external_registrations()
        record = self._snapshot_record()
        if record.exists():
            self._restore_from_snapshot(json.loads(record.read_text(encoding="utf-8")))
        else:
            self.say(f"no snapshot in {STATE_DIR}: falling back to backups")
            self._restore_from_backups()

    def restore_external_registrations(self) -> None:
        """Undo external integrations only when this installation is represented in state."""
        snapshot = self._read_json(self._snapshot_record()) or {"existed": {}}
        config = self._read_json(Path.home() / ".claude.json") or {}
        server = (config.get("mcpServers") or {}).get(MCP_NAME, {})
        if str(ROOT).lower() in json.dumps(server).replace("\\\\", "\\").lower():
            self.register_mcp(self.venv_python(), remove=True)
        if any(key in snapshot["existed"] for key in VSCODE_TRACKED):
            self.unregister_logon_task()
            self.unlink_extension()

    def _restore_from_snapshot(self, snapshot: dict) -> None:
        """Restore every tracked file using the bytes copied under STATE_DIR/"files"."""
        for key, existed in snapshot["existed"].items():
            copy = STATE_DIR / self.SNAPSHOT_FILES_DIR / key
            self._restore_one(key, existed, copy.read_bytes() if copy.exists() else None)

    def _restore_from_backups(self) -> None:
        """Restore every TRACKED file from its earliest backup, if there is one.

        Only the Claude files are covered: a legacy install predates the VS Code tracking, so a
        VS Code key would have no backup to fall back on.
        """
        for key in TRACKED:
            backup = self._earliest_backup(key)
            if backup is None:
                self.say(f"no backup for {self.tracked_path(key)}: left as it is")
                continue
            self._restore_one(key, True, backup.read_bytes())

    def remove_empty_created_files(self) -> None:
        """Delete created files that the installer left blank.

        Guards against leaving empty files behind: CLAUDE.md counts as blank when it holds only
        whitespace, a JSON file when is_blank_json accepts its content. Without a snapshot nothing
        is removed.
        """
        record = self._snapshot_record()
        if not record.exists():
            self.say(f"no snapshot in {STATE_DIR}: nothing to clean up")
            return
        existed = json.loads(record.read_text(encoding="utf-8"))["existed"]
        for key in self.BLANK_WHEN_EMPTY + VSCODE_TRACKED:
            target = self.tracked_path(key)
            if existed.get(key, True) or not target.exists() or not self._is_blank(target):
                continue
            self.say(f"remove {target} (created blank by foremankit)")
            if not self.dry:
                target.unlink()

    @classmethod
    def _is_blank(cls, path: Path) -> bool:
        """Return True when the file is whitespace-only, or JSON that still holds no setting."""
        text = path.read_text(encoding="utf-8")
        if path.suffix == ".json":
            try:
                return cls.is_blank_json(json.loads(text))
            except ValueError:
                return False
        return not text.strip()

    def tracked_path(self, key: str) -> Path:
        """Resolve a snapshot key to its absolute path.

        Keys starting with "vscode/" live under the VS Code user folder; "bin/" keys use
        ~/.local/bin. Other keys live under CLAUDE_HOME. The prefix stays part of the key so STATE_DIR/"files" keeps one flat layout.
        """
        if key.startswith("bin/"):
            return Path.home() / ".local" / "bin" / key.removeprefix("bin/")
        relative = key.removeprefix("vscode/")
        base = self.vscode_user_dir() if key.startswith("vscode/") else CLAUDE_HOME
        return base / relative

    @staticmethod
    def is_blank_json(data: dict) -> bool:
        """Return True when a settings/tasks JSON holds nothing foremankit cares about.

        `{}` is blank; so is the VS Code tasks skeleton, which only carries the format version and
        an empty task list and therefore proves the installer created the file.
        """
        without_version = {key: value for key, value in data.items() if key != "version"}
        if not without_version:
            return True
        return without_version == {"tasks": []}

    def leftovers(self) -> list[str]:
        """Return human-readable traces of foremankit that remain on this machine.

        Checks the agent files, the CLAUDE.md block, the settings.json hooks, the VS Code
        gateway env entries, the autostart tasks and the traces of a pre-rename agentkit
        installation. A missing or unparsable file is skipped, and STATE_DIR is deliberately never
        reported. [] means a clean setup.
        """
        vscode = Installer.vscode_user_dir()
        found: list[str] = []
        found += [f"{vendor} lead {kind} still recorded"
                  for kind, vendors in self._lead_record().items() for vendor in vendors]
        found += self._leftover_agents()
        found += self._leftover_rules()
        found += self._leftover_hooks()
        found += self._leftover_gateway_env(vscode / "settings.json")
        found += self._leftover_tasks(vscode / "tasks.json")
        found += [f"Task Scheduler entry {LOGON_TASK} still present"] if self.logon_task_registered() else []
        link = self.extension_dir()
        found += [f"VS Code panel extension still linked: {link}"] if (link.is_symlink() or link.exists()) else []
        found += self._leftover_legacy_rules()
        found += self._leftover_legacy_tasks(vscode / "tasks.json")
        return found

    def report_status(self) -> None:
        """List every integration and the exact tracked files and permissions restore affects."""
        for feature, present in {**self.installed_features(), **self.lead_features()}.items():
            print(f"{feature}: {'installed' if present else 'missing'}")
        record = self._read_json(self._snapshot_record()) or {"existed": {}}
        for key, existed in record["existed"].items():
            print(f"restore would {'restore original' if existed else 'remove'}: {key}")
        marker = self._read_json(STATE_DIR / PERMISSIONS_MARKER) or {"rules": []}
        for rule in marker["rules"]:
            print(f"restore would remove permission: {rule}")
        print("restore also removes: MCP entry, VS Code panel, gateway autostart")

    def installed_features(self) -> dict[str, bool]:
        """Inspect integration files without creating or changing anything."""
        vscode = self.vscode_user_dir()
        settings = self._read_json(CLAUDE_HOME / "settings.json") or {}
        allowed = settings.get("permissions", {}).get("allow", [])
        mcp = self._read_json(Path.home() / ".claude.json") or {}
        return {
            "hooks": bool(self._leftover_hooks()),
            "MCP entry": MCP_NAME in mcp.get("mcpServers", {}),
            "agents": bool(self._leftover_agents()),
            "CLAUDE.md block": bool(self._leftover_rules()),
            "reference file": (CLAUDE_HOME / REFERENCE_NAME).exists(),
            "VS Code settings": bool(self._leftover_gateway_env(vscode / "settings.json")),
            "tasks": bool(self._leftover_tasks(vscode / "tasks.json")),
            "gateway autostart": self.logon_task_registered(),
            "VS Code panel": self.extension_dir().exists(),
            "wrappers": any(self.tracked_path(key).exists() for key in AGENT_RUN_TRACKED),
            "permissions": any(rule in allowed for rule in foremankit_permission_rules()),
        }

    def _leftover_agents(self) -> list[str]:
        """Return one message per foremankit agent file still under CLAUDE_HOME/agents."""
        found = []
        for name in AGENTS:
            path = CLAUDE_HOME / "agents" / name
            if path.exists():
                found.append(f"agent file still present: {path}")
        return found

    def _leftover_rules(self) -> list[str]:
        """Return a message when the BEGIN marker is still in CLAUDE.md, else []."""
        path = CLAUDE_HOME / "CLAUDE.md"
        if path.exists() and BEGIN in path.read_text(encoding="utf-8"):
            return [f"rules block {BEGIN} still present in {path}"]
        return []

    def _leftover_hooks(self) -> list[str]:
        """Return a message when settings.json still holds an foremankit hook command, else []."""
        path = CLAUDE_HOME / "settings.json"
        data = self._read_json(path)
        if data is None:
            return []
        text = json.dumps(data)
        marks = (HOOK_MARK, SESSION_HOOK_MARK, CHECKPOINT_HOOK_MARK, NUDGE_HOOK_MARK, GUARD_HOOK_MARK, NIGHT_HOOK_MARK)
        marks += tuple(script for script, matcher in GUARD_SCRIPTS)
        found = [mark for mark in marks if mark in text]
        return [f"hook {', '.join(found)} still registered in {path}"] if found else []

    def _leftover_gateway_env(self, path: Path) -> list[str]:
        """Return a message when the VS Code settings still point the plugin at the gateway."""
        data = self._read_json(path)
        if data is None:
            return []
        entries = data.get("claudeCode.environmentVariables", [])
        names = {entry.get("name") for entry in entries if isinstance(entry, dict)}
        found = sorted(names & set(GATEWAY_ENV + SLOT_ENV))
        return [f"VS Code env {', '.join(found)} still set in {path}"] if found else []

    def _leftover_tasks(self, path: Path) -> list[str]:
        """Return a message when the VS Code tasks.json still holds an foremankit autostart task."""
        data = self._read_json(path)
        if data is None:
            return []
        labels = {task.get("label") for task in data.get("tasks", [])}
        found = sorted(label for label in labels & {TASK_ROUTER, TASK_SERVER})
        return [f"autostart task {', '.join(found)} still in {path}"] if found else []

    @staticmethod
    def _read_json(path: Path) -> dict | None:
        """Return the parsed JSON object at `path`, or None when the file is missing or invalid."""
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    def gateway_references(self) -> list[str]:
        """Places that still point Claude Code at the local gateway (stopping it would cut the cloud off).

        Claude Code reads ANTHROPIC_BASE_URL at start, so a reference left in the VS Code settings, in
        ~/.claude/settings.json ("env") or in the environment of this shell means a dead gateway port
        and no connection to the Anthropic cloud at all.
        """
        port = (yaml_load(ROOT / "config" / "orchestrator.yaml") or {}).get("port", 8081)
        needle = f"127.0.0.1:{port}"
        found = list(self._leftover_gateway_env(self.vscode_user_dir() / "settings.json"))
        env_of_claude = (self._read_json(CLAUDE_HOME / "settings.json") or {}).get("env") or {}
        if needle in str(env_of_claude.get("ANTHROPIC_BASE_URL", "")):
            found.append(f"ANTHROPIC_BASE_URL in {CLAUDE_HOME / 'settings.json'} (env)")
        if needle in os.environ.get("ANTHROPIC_BASE_URL", ""):
            found.append("ANTHROPIC_BASE_URL in the environment of this shell")
        return found

    def purge_state(self) -> None:
        """Delete STATE_DIR with everything inside it, and nothing else.

        In dry-run mode it only reports. A missing STATE_DIR is a no-op, so calling it twice is safe.
        """
        self._purge_gateway_files()
        if not STATE_DIR.exists():
            self.say(f"nothing to purge: {STATE_DIR} does not exist")
            return
        self.say(f"remove state folder {STATE_DIR}")
        if not self.dry:
            shutil.rmtree(STATE_DIR)

    def _purge_gateway_files(self) -> None:
        """Delete the gateway's context counter and its logs; missing files are fine."""
        paths = [STATE_DIR.parent / name for name in GATEWAY_RUNTIME_FILES]
        paths += [TEMP_DIR / name for name in GATEWAY_LOG_FILES]
        for path in paths:
            if path.exists():
                self.say(f"remove {path}")
                if not self.dry:
                    path.unlink()

    def stop_services(self) -> int:
        """Stop the foremankit processes started from this folder; return how many matched.

        Only processes whose command line mentions this repository and an foremankit marker are
        stopped. In dry-run mode it reports them without sending any signal.
        """
        matches = select_foremankit_processes(list_processes(), ROOT, os.getpid())
        for pid, command in matches:
            self.say(f"stop pid {pid}: {command.strip()}")
            if self.dry:
                continue
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(pid), "/F"], check=False)
            else:
                os.kill(pid, signal.SIGTERM)
        return len(matches)

    def _record_auto_tasks_marker(self, settings_path: Path) -> None:
        """Write STATE_DIR/AUTO_TASKS_MARKER when the installer is the one adding the key.

        Records allowAutomaticTasks=true only when the user file has no such key yet and the
        marker is missing, so a value the user had is never attributed to foremankit.
        """
        marker = STATE_DIR / AUTO_TASKS_MARKER
        if self.dry or marker.exists():
            return
        settings = self._read_json(settings_path) or {}
        if AUTO_TASKS_KEY in settings:
            return
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(json.dumps({"allowAutomaticTasks": True}) + "\n", encoding="utf-8")
        self.say(f"recorded installer-added {AUTO_TASKS_KEY} in {marker}")

    def _without_auto_tasks(self, data: dict) -> dict:
        """Return a copy of `data` without AUTO_TASKS_KEY when the installer added it.

        The key is kept when the marker is absent (a user value) or when the current value is not
        the "auto" the installer wrote, so uninstall never touches a user setting.
        """
        marker = STATE_DIR / AUTO_TASKS_MARKER
        added_by_us = marker.exists() and json.loads(marker.read_text(encoding="utf-8")).get("allowAutomaticTasks")
        if not added_by_us or data.get(AUTO_TASKS_KEY) != "auto":
            return data
        return {key: value for key, value in data.items() if key != AUTO_TASKS_KEY}

    def migrate_config_dir(self) -> bool:
        """Move ~/.config/agentkit to the foremankit folder; return whether it was there.

        When both folders exist the legacy files are copied without overwriting anything the user
        already has in the new folder. In dry-run mode nothing is moved or copied. Raises OSError
        when the filesystem refuses the move.
        """
        if not LEGACY_CONFIG_DIR.exists():
            return False
        self.say(f"migrate {LEGACY_CONFIG_DIR} -> {STATE_DIR.parent}")
        if self.dry:
            return True
        target = STATE_DIR.parent
        if target.exists() and any(target.iterdir()):
            self._copy_missing_legacy_files()
            return True
        if target.exists():
            target.rmdir()   # shutil.move would put the folder INSIDE an existing empty target
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(LEGACY_CONFIG_DIR), str(target))
        return True

    def _copy_missing_legacy_files(self) -> None:
        """Copy legacy config files that are missing in the new folder; never overwrite.

        Both folders exist, so the user already ran the new installer: only files the new folder
        does not have yet are brought over, and the legacy folder is left in place.
        """
        for source in LEGACY_CONFIG_DIR.rglob("*"):
            if not source.is_file():
                continue
            target = STATE_DIR.parent / source.relative_to(LEGACY_CONFIG_DIR)
            if target.exists():
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            self.say(f"copied legacy {source} -> {target}")

    def remove_legacy_rules_block(self) -> None:
        """Strip the old BEGIN/END agentkit block from CLAUDE.md, keeping the surrounding text.

        The current foremankit block, if any, is not touched; the block of the previous name only
        existed before the rename. Does nothing when CLAUDE.md is missing or carries no such block.
        """
        target = CLAUDE_HOME / "CLAUDE.md"
        if not target.exists():
            return
        current = target.read_text(encoding="utf-8")
        if LEGACY_BEGIN not in current or LEGACY_END not in current:
            return
        head, rest = current.split(LEGACY_BEGIN, 1)
        _, tail = rest.split(LEGACY_END, 1)
        self.write(target, f"{head}\n{tail}")

    def remove_legacy_tasks(self) -> None:
        """Drop the old AgentKit autostart tasks from the VS Code tasks.json; user tasks stay.

        Uses write_json so the file is backed up first and left alone when it is not plain JSON.
        Does nothing when the file does not exist.
        """
        path = self.vscode_user_dir() / "tasks.json"
        if not path.exists():
            return
        self.write_json(path, lambda data: {**data, "tasks": [
            task for task in data.get("tasks", []) if task.get("label") not in LEGACY_TASK_LABELS]})

    def remove_legacy_mcp(self) -> None:
        """Unregister the old "agentkit" MCP server from the user scope when it is registered.

        Silence is the expected outcome: without the `claude` CLI, or when the old server was never
        added, there is nothing to undo. Mirrors register_mcp(remove=True), only with the old name.
        """
        claude = find_claude()
        if not claude:
            return
        existing = subprocess.run([claude, "mcp", "get", LEGACY_MCP_NAME],
                                  text=True, capture_output=True, check=False)
        if existing.returncode != 0:
            return
        self.run([claude, "mcp", "remove", LEGACY_MCP_NAME, "--scope", "user"], check=False)

    def migrate_legacy(self) -> None:
        """Run every step that undoes an old "agentkit" installation in one call.

        Order: the config folder first (the keys live there), then the file edits. Safe to call on
        a machine that never saw the old name: every step checks for its own traces.
        """
        self.migrate_config_dir()
        self.remove_legacy_rules_block()
        self.remove_legacy_tasks()
        self.remove_legacy_mcp()

    def _leftover_legacy_rules(self) -> list[str]:
        """Return a message when the old agentkit BEGIN marker is still in CLAUDE.md, else []."""
        path = CLAUDE_HOME / "CLAUDE.md"
        if path.exists() and LEGACY_BEGIN in path.read_text(encoding="utf-8"):
            return [f"legacy rules block {LEGACY_BEGIN} still present in {path}"]
        return []

    def _leftover_legacy_tasks(self, path: Path) -> list[str]:
        """Return a message when the VS Code tasks.json still holds an old AgentKit task."""
        data = self._read_json(path)
        if data is None:
            return []
        labels = {task.get("label") for task in data.get("tasks", [])}
        found = sorted(label for label in labels & set(LEGACY_TASK_LABELS))
        return [f"legacy autostart task {', '.join(found)} still in {path}"] if found else []

    # ------------------------------------------------------------ steps
    def venv_python(self) -> Path:
        """Path of the project venv's interpreter (Scripts\\python.exe on Windows, bin/python elsewhere)."""
        sub = "Scripts/python.exe" if os.name == "nt" else "bin/python"
        return ROOT / ".venv" / sub

    def make_venv(self) -> Path:
        """Create the project venv if needed and install the package in editable mode; returns its interpreter."""
        py = self.venv_python()
        if py.exists():
            self.say(f"venv exists: {py.parent.parent}")
        else:
            self.say(f"create venv {ROOT / '.venv'}")
            if not self.dry:
                venv.create(ROOT / ".venv", with_pip=True)
        if self.already_installed(py):
            # Re-running pip while the MCP server is up fails on the locked foremankit-mcp.exe and leaves a
            # half-uninstalled package behind. An editable install needs no refresh for code changes.
            self.say("package already installed (editable) from this folder: skipping pip")
            return py
        self.run([str(py), "-m", "pip", "install", "--quiet", "--upgrade", "pip"])
        self.run([str(py), "-m", "pip", "install", "--quiet", "-e", f"{ROOT}[dev]"])
        return py

    def already_installed(self, py: Path) -> bool:
        """True when this venv already imports foremankit from this project folder (editable install)."""
        if self.dry or not py.exists():
            return False
        probe = "import foremankit,pathlib;print(pathlib.Path(foremankit.__file__).resolve())"
        done = subprocess.run([str(py), "-c", probe], cwd=Path.home(), text=True, capture_output=True, check=False)
        return done.returncode == 0 and Path(done.stdout.strip()).is_relative_to(ROOT)

    def install_agents(self) -> None:
        """Copy the bundled subagent definitions into ~/.claude/agents."""
        self.take_snapshot(tuple(f"agents/{name}" for name in AGENTS))
        for name in AGENTS:
            src = ROOT / "claude" / "agents" / name
            self.write(CLAUDE_HOME / "agents" / name, src.read_text(encoding="utf-8"))

    @staticmethod
    def merged_claude_md(current: str, block: str | None) -> str:
        """Insert/replace/remove the BEGIN/END block; idempotent."""
        if BEGIN in current and END in current:
            head, rest = current.split(BEGIN, 1)
            _, tail = rest.split(END, 1)
            head, tail = head.rstrip("\n"), tail.lstrip("\n")
        else:
            head, tail = current.rstrip("\n"), ""
        parts = [part for part in (head, f"{BEGIN}\n{block.strip()}\n{END}" if block else "", tail) if part]
        return "\n\n".join(parts) + "\n"

    def _lead_record(self) -> dict:
        """Read ownership separately from the original-file snapshots."""
        return self._read_json(STATE_DIR / LEAD_MARKER) or {"rules": [], "mcp": []}

    def _save_lead_record(self, record: dict) -> None:
        """Persist successful additions immediately so a later failure stays removable."""
        if not self.dry:
            destination = STATE_DIR / LEAD_MARKER
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")

    def install_lead_rules(self, enabled: bool) -> None:
        """Install global lead instructions only for available CLI vendors on opt-in."""
        if not enabled:
            return
        from foremankit import lead, lead_rules
        record = self._lead_record()
        for vendor in lead.CLI_VENDORS:
            if not lead._find_binary(vendor):
                self.say(f"{vendor}: CLI missing; skipping lead rules and MCP")
                continue
            self.say(f"install {vendor} lead rules: {lead_rules.rules_path(vendor)}")
            if self.dry:
                self.say(f"{vendor}: would register MCP" if vendor in LEAD_MCP_VENDORS
                         else "agy uses the fk shell command")
                continue
            lead_rules.install(vendor)
            record["rules"] = list(dict.fromkeys([*record["rules"], vendor]))
            self._save_lead_record(record)
            self._install_lead_mcp(vendor, record)

    def _install_lead_mcp(self, vendor: str, record: dict) -> None:
        """Preserve existing registrations; claim only successfully added MCP entries."""
        from foremankit import lead
        if vendor not in LEAD_MCP_VENDORS or vendor in record["mcp"]:
            return
        if self._lead_mcp_present(vendor):
            self.say(f"{vendor}: preserving existing {MCP_NAME} MCP entry")
            return
        result = lead.register_mcp(vendor)
        self.say(result["message"])
        if result["ok"]:
            record["mcp"].append(vendor)
            self._save_lead_record(record)

    @staticmethod
    def _lead_mcp_present(vendor: str) -> bool:
        """Inspect global configuration without running a CLI or changing user files."""
        home = Path.home()
        if vendor == "codex":
            path = home / ".codex/config.toml"
            content = path.read_text(encoding="utf-8") if path.exists() else ""
            return bool(re.search(r"(?m)^\s*\[mcp_servers\.[\"']?foremankit[\"']?\]", content))
        paths = (home / ".config/opencode/opencode.json",
                 home / ".config/opencode/opencode.jsonc")
        # A conservative name check also protects commented JSON from being overwritten.
        return any(path.exists() and re.search(r'"foremankit"\s*:',
                   path.read_text(encoding="utf-8")) for path in paths)

    def remove_lead_rules(self) -> None:
        """Remove recorded rules and MCP additions, retaining failed removals for retry."""
        from foremankit import lead_rules
        record = self._lead_record()
        for vendor in tuple(record["rules"]):
            self.say(f"remove {vendor} lead rules")
            if not self.dry:
                lead_rules.uninstall(vendor)
                record["rules"].remove(vendor)
                self._save_lead_record(record)
        for vendor in tuple(record["mcp"]):
            self._remove_lead_mcp(vendor, record)
        marker = STATE_DIR / LEAD_MARKER
        if not self.dry and not any(record.values()) and marker.exists():
            marker.unlink()

    def _remove_lead_mcp(self, vendor: str, record: dict) -> None:
        """Remove only the named server, preserving all other vendor configuration."""
        from foremankit import lead
        binary = lead._find_binary(vendor)
        if not binary:
            self.say(f"! Install {vendor} to remove its recorded MCP entry; retry --uninstall.")
            return
        command = [binary, "mcp", "remove", MCP_NAME]
        if vendor == "opencode":
            command.append("--global")
        completed = self.run(command, check=False)
        if completed is not None and completed.returncode:
            self.say(f"! Cannot remove {vendor} MCP: {completed.stderr}; retry --uninstall.")
        elif not self.dry:
            record["mcp"].remove(vendor)
            self._save_lead_record(record)

    def lead_features(self) -> dict[str, bool]:
        """Report rules on disk and recorded MCP entries without invoking vendors."""
        from foremankit import lead, lead_rules
        features = {}
        for vendor in lead.CLI_VENDORS:
            path = lead_rules.rules_path(vendor)
            content = path.read_text(encoding="utf-8") if path.exists() else ""
            features[f"{vendor} lead rules"] = bool(content) if vendor == "agy" else (
                lead_rules.BEGIN_MARKER in content and lead_rules.END_MARKER in content)
            if vendor in LEAD_MCP_VENDORS:
                features[f"{vendor} lead MCP"] = self._lead_mcp_present(vendor)
        return features

    def install_agent_run(self, enabled: bool) -> None:
        """Install opt-in command wrappers and narrowly scoped Claude permissions."""
        if not enabled:
            print("Hint: --agent-run installs fk wrappers and agent command permissions.")
            return
        self.take_snapshot(AGENT_RUN_TRACKED)
        if any(char.isspace() for char in ROOT.as_posix()):
            print("! Skipping direct executable permissions: path contains whitespace; use fk.")
        executable = self.venv_python().parent / (
            "foremankit.exe" if os.name == "nt" else "foremankit")
        self.write(self.tracked_path("bin/fk.cmd"), f'@echo off\n"{executable}" %*\n')
        wrapper = self.tracked_path("bin/fk")
        # A POSIX shebang needs LF even when installation runs on Windows.
        self.write(wrapper, f'#!/bin/sh\nexec {shlex.quote(executable.as_posix())} "$@"\n',
                   newline="\n")
        if not self.dry:
            wrapper.chmod(WRAPPER_MODE)
        self.write_json(CLAUDE_HOME / "settings.json", self.agent_run_permissions)
        search_paths = [Path(entry) for entry in os.get_exec_path()]
        if wrapper.parent not in search_paths:
            print(f"! Add {wrapper.parent} to PATH before calling fk.")
        print("Lead: read the added permissions; agent-merge always needs lead review.")

    def agent_run_permissions(self, data: dict) -> dict:
        """Merge rules and record only permissions absent immediately before this step."""
        merged = json.loads(json.dumps(data))
        allowed = merged.setdefault("permissions", {}).setdefault("allow", [])
        added = [rule for rule in foremankit_permission_rules() if rule not in allowed]
        for rule in added:
            print(f"  add permission {rule}")
        marker = STATE_DIR / PERMISSIONS_MARKER
        owned = self._read_json(marker) or {"rules": []}
        owned["rules"] = list(dict.fromkeys(owned["rules"] + added))
        if not self.dry and added:
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text(json.dumps(owned, indent=2) + "\n", encoding="utf-8")
        allowed.extend(added)
        return merged

    def remove_agent_run(self) -> None:
        """Restore wrappers and remove only permissions explicitly recorded as ours."""
        record = self._read_json(self._snapshot_record()) or {"existed": {}}
        marker = self._read_json(STATE_DIR / PERMISSIONS_MARKER) or {"rules": []}
        settings = CLAUDE_HOME / "settings.json"
        if settings.exists() and marker["rules"]:
            self.write_json(settings,
                            lambda data: self.without_agent_permissions(data, marker))
        for key in AGENT_RUN_TRACKED:
            if key in record["existed"]:
                copy = STATE_DIR / self.SNAPSHOT_FILES_DIR / key
                self._restore_one(key, record["existed"][key],
                                  copy.read_bytes() if copy.exists() else None)
        if not self.dry and (STATE_DIR / PERMISSIONS_MARKER).exists():
            (STATE_DIR / PERMISSIONS_MARKER).unlink()

    @staticmethod
    def without_agent_permissions(data: dict, marker: dict) -> dict:
        """Remove recorded additions while preserving all other user permissions."""
        merged = json.loads(json.dumps(data))
        permissions = merged.get("permissions", {})
        if "allow" in permissions:
            permissions["allow"] = [rule for rule in permissions["allow"]
                                    if rule not in marker["rules"]]
        if permissions == {"allow": []}:
            merged.pop("permissions")
        return merged

    def install_rules(self, remove: bool = False) -> None:
        """Insert, refresh or (on uninstall) remove the foremankit block in ~/.claude/CLAUDE.md."""
        target = CLAUDE_HOME / "CLAUDE.md"
        current = target.read_text(encoding="utf-8") if target.exists() else ""
        block = None if remove else (ROOT / "claude" / "CLAUDE.global.md").read_text(encoding="utf-8")
        new = self.merged_claude_md(current, block)
        self.install_reference(remove)
        if new.strip() == current.strip():
            self.say(f"unchanged {target}")
            return
        self.write(target, new)

    def install_reference(self, remove: bool) -> None:
        """Write (or, on uninstall, remove and restore) ~/.claude/foremankit-reference.md, the on-demand long rules."""
        path = CLAUDE_HOME / REFERENCE_NAME
        if not remove:
            self.write(path, (ROOT / "claude" / REFERENCE_NAME).read_text(encoding="utf-8"))
        elif path.exists():
            self.backup(path)
            self.say(f"remove {path}")
            if not self.dry:
                path.unlink()
            self.restore_tracked(REFERENCE_NAME)

    def mcp_command(self, py: Path) -> Path:
        """Console script, not `python -m`: -m puts the cwd on sys.path, and a project folder
        named `foremankit/` would then shadow the installed package (CONNECTION_CLOSED)."""
        return py.with_name("foremankit-mcp.exe" if os.name == "nt" else "foremankit-mcp")

    def register_mcp(self, py: Path, remove: bool = False) -> None:
        """Register (or on uninstall remove) the foremankit MCP server with the `claude` CLI."""
        claude = find_claude()
        cmd = self.mcp_command(py)
        if not claude:
            print("! `claude` CLI not found on PATH; register manually:")
            print(f"  claude mcp add --scope user {MCP_NAME} -- \"{cmd}\"")
            return
        existing = None if self.dry else subprocess.run(
            [claude, "mcp", "get", MCP_NAME], text=True, capture_output=True, check=False)
        present = bool(existing and existing.returncode == 0)
        if present and not remove and str(cmd).lower() in existing.stdout.lower():
            self.say(f"MCP '{MCP_NAME}' already registered with {cmd}")
            return
        if present or self.dry:
            self.run([claude, "mcp", "remove", MCP_NAME, "--scope", "user"], check=False)
        if not remove:
            # No -e KEY=... on purpose: keys would be written into ~/.claude.json.
            self.run([claude, "mcp", "add", "--scope", "user", MCP_NAME, "--", str(cmd)])

    def install_hooks(self, py: Path, remove: bool = False, only: str | None = None) -> None:
        """Merge the hooks into ~/.claude/settings.json: the notify hook (Pre/PostToolUse on the delegate tool) and the
        session-length reminder (UserPromptSubmit), the auto-checkpoint and the delegation counter (UserPromptSubmit +
        PostToolUse on Write|Edit|Bash). `only` = "notify" | "session" | "checkpoint" | "nudge" limits it to one of them."""
        target = CLAUDE_HOME / "settings.json"
        try:
            data = json.loads(target.read_text(encoding="utf-8-sig")) if target.exists() else {}
        except ValueError:
            print(f"! {target} is not valid JSON: hook not installed, fix the file and re-run")
            return
        hooks = data.setdefault("hooks", {})
        _apply_hooks(hooks, py, remove, only)
        if not hooks:
            data.pop("hooks")
        text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
        if target.exists() and json.loads(target.read_text(encoding="utf-8-sig")) == data:
            self.say(f"unchanged {target}")
            return
        self.backup(target)
        self.say(f"{'remove' if remove else 'write'} hooks in {target}")
        if not self.dry:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")   # no BOM: Node's JSON.parse rejects it

    # ------------------------------------------------------------ local orchestrator (VS Code)
    @staticmethod
    def vscode_user_dir() -> Path:
        """Per-OS folder of the VS Code user settings."""
        if sys.platform == "win32":
            return Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")) / "Code" / "User"
        if sys.platform == "darwin":
            return Path.home() / "Library" / "Application Support" / "Code" / "User"
        return Path.home() / ".config" / "Code" / "User"

    @staticmethod
    # codecheck: allow too-many-parameters (the call sites and tests pass these positionally; the VS Code keys stay explicit)
    def merged_vscode_settings(data: dict, base_url: str, model_id: str, remove: bool = False, tasks: bool = False,
                               extra: dict | None = None) -> dict:
        """Add (or remove) the gateway entries and the picker entries in claudeCode.environmentVariables; others stay.

        `extra` overrides or adds entries (the picker env); the picker slot names are always dropped first."""
        values = {**dict(zip(GATEWAY_ENV, (base_url, model_id, PICKER_NAME))), **(extra or {})}
        dropped = set(GATEWAY_ENV) | set(SLOT_ENV)
        entries = [entry for entry in data.get("claudeCode.environmentVariables", []) if entry.get("name") not in dropped]
        if not remove:
            entries += [{"name": name, "value": value} for name, value in values.items()]
        merged = {**data, "claudeCode.environmentVariables": entries}
        if not entries:
            merged.pop("claudeCode.environmentVariables")
        if tasks and not remove:
            merged.setdefault("task.allowAutomaticTasks", "auto")   # only needed when a folder-open task is added
        return merged

    @staticmethod
    def merged_vscode_tasks(data: dict, tasks: list[dict], remove: bool = False, drop_labels: tuple = ()) -> dict:
        """Replace the tasks with the same labels (or just remove them); `drop_labels` are removed too. User tasks stay."""
        labels = {task["label"] for task in tasks} | set(drop_labels)
        kept = [task for task in data.get("tasks", []) if task.get("label") not in labels]
        merged = {"version": "2.0.0", **data, "tasks": kept if remove else kept + tasks}
        return merged

    def autostart_tasks(self, py: Path) -> list[dict]:
        """VS Code folder-open tasks: only the gateway, and only off Windows (Windows uses the logon task)."""
        if sys.platform == "win32":
            return []
        router = f'powershell -NoProfile -ExecutionPolicy Bypass -File "{ROOT / "llama" / "Start-Router.ps1"}"'
        return [{"label": TASK_ROUTER, "type": "shell", "command": router, "runOptions": {"runOn": "folderOpen"},
                 "presentation": {"reveal": "silent", "panel": "dedicated", "close": True}}]

    def register_logon_task(self) -> None:
        """Windows: start the gateway at logon through Task Scheduler (no-op script when it already runs)."""
        if sys.platform != "win32":
            print("! no autostart here: start the gateway with `foremankit-gateway` or let VS Code run the task")
            return
        script = str(ROOT / "llama" / "Start-Router.ps1").replace("'", "''")  # sits inside a single-quoted PowerShell string
        # conhost --headless: no console window flashes every few minutes; the repeating trigger restarts a dead gateway
        command = (f"$a = New-ScheduledTaskAction -Execute 'conhost.exe' -Argument '--headless powershell.exe -NoProfile "
                   f"-ExecutionPolicy Bypass -File \"{script}\"'; "
                   f"$logon = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME; $logon.Delay = '{LOGON_DELAY}'; "
                   f"$again = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes {REVIVE_MINUTES}) "
                   f"-RepetitionDuration (New-TimeSpan -Days 3650); "
                   f"$s = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew "
                   f"-ExecutionTimeLimit (New-TimeSpan -Minutes 5); "
                   f"Register-ScheduledTask -TaskName '{LOGON_TASK}' -Action $a -Trigger @($logon, $again) -Settings $s -Force | Out-Null; "
                   f"Start-ScheduledTask -TaskName '{LOGON_TASK}'")
        self.say(f"register Task Scheduler entry '{LOGON_TASK}' (gateway at logon)")
        if os.environ.get(SCHEDULER_OFF_ENV):
            _fake_scheduler["registered"] = not self.dry
        elif not self.dry:
            subprocess.run(["powershell", "-NoProfile", "-Command", command], check=False)

    def unregister_logon_task(self) -> None:
        """Windows: remove the Task Scheduler entry; missing is fine."""
        if sys.platform != "win32":
            return
        self.say(f"remove Task Scheduler entry '{LOGON_TASK}'")
        if os.environ.get(SCHEDULER_OFF_ENV):
            _fake_scheduler["registered"] = _fake_scheduler["registered"] and self.dry
        elif not self.dry:
            subprocess.run(["powershell", "-NoProfile", "-Command",
                            f"Unregister-ScheduledTask -TaskName '{LOGON_TASK}' -Confirm:$false -ErrorAction SilentlyContinue"],
                           check=False)

    @staticmethod
    def extension_dir() -> Path:
        """Where VS Code looks for the ForemanKit panel: <publisher>.<name>-<version> under ~/.vscode/extensions."""
        manifest = json.loads((ROOT / "vscode-extension" / "package.json").read_text(encoding="utf-8"))
        folder = Path(os.environ.get(EXTENSIONS_DIR_ENV) or Path.home() / ".vscode" / "extensions")
        return folder / f"{manifest['publisher']}.{manifest['name']}-{manifest['version']}"

    def link_extension(self) -> None:
        """Make the panel visible in VS Code: a directory link to vscode-extension/ (updates with the repository)."""
        target, link = ROOT / "vscode-extension", self.extension_dir()
        self.say(f"link VS Code extension {link} -> {target}")
        if self.dry or link.exists():
            return
        link.parent.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, check=False)
        else:
            link.symlink_to(target, target_is_directory=True)

    def unlink_extension(self) -> None:
        """Remove only the link, never the repository folder it points to."""
        link = self.extension_dir()
        self.say(f"remove VS Code extension link {link}")
        if self.dry or not (link.is_symlink() or link.exists()):
            return
        link.unlink() if link.is_symlink() else os.rmdir(link)

    @staticmethod
    def logon_task_registered() -> bool:
        """True when the Task Scheduler entry exists (always False off Windows)."""
        if os.environ.get(SCHEDULER_OFF_ENV):
            return _fake_scheduler["registered"]
        if sys.platform != "win32":
            return False
        query = subprocess.run(["powershell", "-NoProfile", "-Command",
                                f"Get-ScheduledTask -TaskName '{LOGON_TASK}' -ErrorAction Stop | Out-Null"],
                               capture_output=True, check=False)
        return query.returncode == 0

    def write_json(self, path: Path, build) -> None:
        """Read a JSON file ({} if absent), apply `build(data) -> data`, write it back if changed (backup first)."""
        try:
            current = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}
        except ValueError:
            print(f"! {path} is not plain JSON (comments?): not touched, edit it by hand (see README)")
            return
        data = build(current)
        if data == current:
            self.say(f"unchanged {path}")
            return
        self.write(path, json.dumps(data, indent=4, ensure_ascii=False) + "\n")

    def ensure_llama_server(self, download: bool) -> None:
        """llama/LLAMA.CPP/llama-server is not in git: download it on request (--with-llama), else say how."""
        server = ROOT / "llama" / "LLAMA.CPP" / ("llama-server.exe" if os.name == "nt" else "llama-server")
        if server.exists():
            self.say(f"llama-server present: {server}")
        elif download and not self.dry:
            subprocess.run([sys.executable, str(ROOT / "llama" / "get_llama.py")], check=False)
        else:
            print("! llama-server is missing (no local models without it): run  python install.py --local-orchestrator "
                  "--with-llama  or  python llama/get_llama.py  (downloads about 150-650 MB from GitHub, sha256-checked)")

    def enable_router_mode(self, py: Path) -> None:
        """Router mode: Claude Code in VS Code goes through the gateway (the local models become available).

        Writes the three gateway entries into the VS Code settings and makes sure the gateway runs (Task Scheduler logon
        entry on Windows, a folder-open VS Code task elsewhere). Claude Code reads the settings only when a window starts."""
        cfg = yaml_load(ROOT / "config" / "orchestrator.yaml")
        base_url = f"http://127.0.0.1:{cfg.get('port', 8081)}"
        model_id, extra = picker_settings(cfg)
        folder = self.vscode_user_dir()
        wanted = self.autostart_tasks(py)
        if wanted:
            self._record_auto_tasks_marker(folder / "settings.json")   # before the write: afterwards the key always exists
        self.write_json(folder / "settings.json",
                        lambda data: self.merged_vscode_settings(data, base_url, model_id, False, bool(wanted), extra))
        if wanted:
            self.write_json(folder / "tasks.json", lambda data: self.merged_vscode_tasks(data, wanted, False, (TASK_SERVER,)))
        self.write_json(CLAUDE_HOME / "settings.json", lambda data: merged_claude_settings(data, model_picker_block(cfg)))
        self.register_logon_task()

    def disable_router_mode(self) -> None:
        """Direct mode (the default): nothing of the router is left in VS Code or in the Task Scheduler.

        Removes the gateway entries from the settings, the folder-open tasks (current and from earlier installs) and the
        logon entry. Nothing is created when VS Code files are missing."""
        cfg = yaml_load(ROOT / "config" / "orchestrator.yaml")
        base_url = f"http://127.0.0.1:{cfg.get('port', 8081)}"
        model_id = (cfg.get("local_models") or ["claude-sonnet-5"])[0]
        self.unregister_logon_task()
        if (CLAUDE_HOME / "settings.json").exists():
            self.write_json(CLAUDE_HOME / "settings.json", lambda data: merged_claude_settings(data, {}))
        folder = self.vscode_user_dir()
        settings, tasks = folder / "settings.json", folder / "tasks.json"
        if settings.exists():
            self.write_json(settings, lambda data: self.merged_vscode_settings(data, base_url, model_id, True))
            self.write_json(settings, self._without_auto_tasks)
        if tasks.exists():
            self.write_json(tasks, lambda data: self.merged_vscode_tasks(data, [], True, (TASK_SERVER, TASK_ROUTER)))

    def router_mode_active(self) -> bool:
        """True when the VS Code user settings still point Claude Code at the local gateway."""
        settings = self.vscode_user_dir() / "settings.json"
        if not settings.exists():
            return False
        port = yaml_load(ROOT / "config" / "orchestrator.yaml").get("port", 8081)
        return f"127.0.0.1:{port}" in settings.read_text(encoding="utf-8-sig", errors="replace")

    def install_local_orchestrator(self, py: Path, remove: bool = False, router: bool = False) -> None:
        """The ForemanKit panel in VS Code. Direct mode stays the default: the router is only set up with `router=True`
        (or later with the panel's "Router mode" switch), and removed again by `remove` or the panel's "Direct mode"."""
        if remove:
            self.disable_router_mode()
            self.unlink_extension()
            return
        self.link_extension()
        if router:
            self.enable_router_mode(py)
        elif self.router_mode_active():
            print("! VS Code is still in ROUTER mode (gateway entries in its settings): open the ForemanKit panel and click "
                  "\"Stop (direct mode)\" - or run  python install.py --local-orchestrator --uninstall  - to talk to Anthropic directly")
        print("  ForemanKit panel installed: reload the VS Code window once and open the helmet icon in the sidebar. "
              "Claude Code talks straight to Anthropic (direct mode); switch to router mode in the panel to use the local models. "
              "The llama-server is not started automatically. Undo: python install.py --uninstall")

    def remove_agents(self) -> None:
        """Remove the foremankit agents; an agent file the user had before the installation comes back."""
        for name in AGENTS:
            path = CLAUDE_HOME / "agents" / name
            if path.exists():
                self.backup(path)
                self.say(f"remove {path}")
                if not self.dry:
                    path.unlink()
            self.restore_tracked(f"agents/{name}")

    @staticmethod
    def check_subagent_override() -> None:
        """Warn when CLAUDE_CODE_SUBAGENT_MODEL is set (in the environment or Claude settings), since it overrides subagent `model:`."""
        found = bool(os.environ.get("CLAUDE_CODE_SUBAGENT_MODEL"))
        settings = CLAUDE_HOME / "settings.json"
        if settings.exists():
            try:
                found |= "CLAUDE_CODE_SUBAGENT_MODEL" in json.loads(settings.read_text(encoding="utf-8")).get("env", {})
            except (ValueError, AttributeError):
                pass
        if found:
            print("! CLAUDE_CODE_SUBAGENT_MODEL is set: it overrides `model:` in subagents. Remove it.")


def yaml_load(path: Path) -> dict:
    """orchestrator.yaml needs PyYAML, which the venv has; fall back to defaults when run outside it."""
    try:
        import yaml
        return yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (ImportError, OSError):
        return {}


def report_keys() -> None:
    """Print each API key or URL the tools read, and whether it is set in the environment."""
    print("\nKeys / URLs (set in env or in .env / ~/.config/foremankit/.env):")
    for key in KEYS:
        print(f"  {key:<26} {'set' if os.environ.get(key) else 'NOT SET'}")


def build_parser() -> argparse.ArgumentParser:
    """The command line of the installer: install, uninstall, restore, check."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    _add_mode_flags(ap)
    _add_install_flags(ap)
    return ap


def _add_mode_flags(ap: argparse.ArgumentParser) -> None:
    """Flags that choose what the run does: dry run, uninstall, check or restore."""
    ap.add_argument("--dry-run", "--dry", action="store_true", help="show actions only")
    ap.add_argument("--uninstall", "--remove", action="store_true",
                    help="remove only what foremankit added; keeps later edits of your files")
    ap.add_argument("--stop-services", action="store_true",
                    help="with --uninstall: also stop the running gateway and llama-server of this folder")
    ap.add_argument("--purge", action="store_true",
                    help="with --uninstall: also delete the install snapshot (--restore-original is then impossible)")
    ap.add_argument("--status", action="store_true", help="report installed features and restore actions")
    ap.add_argument("--check", action="store_true",
                    help="list the traces of foremankit that are still installed (exit code 1 when any)")
    ap.add_argument("--restore-original", action="store_true",
                    help="put CLAUDE.md, settings.json, the agent files and the VS Code files back byte for byte "
                         "as they were before the first install (later edits are lost)")


def _add_install_flags(ap: argparse.ArgumentParser) -> None:
    """Flags that choose which parts of the install run: router mode, llama-server, VS Code panel, Claude Code."""
    ap.add_argument("--agent-run", "--permissions", action="store_true",
                    help="install fk wrappers and agent permissions (never agent-merge)")
    ap.add_argument("--lead-rules", action="store_true",
                    help="install available CLI lead rules and codex/opencode MCP")
    ap.add_argument("--router", action="store_true",
                    help="with --local-orchestrator: also switch Claude Code to router mode (local models); default is direct mode")
    ap.add_argument("--with-llama", action="store_true",
                    help="with --local-orchestrator: download llama-server (llama/get_llama.py) when it is missing")
    ap.add_argument("--local-orchestrator", action="store_true",
                    help="also check/download llama-server; installs the VS Code panel even with --skip-claude "
                         "(the panel itself is installed by default; Claude Code stays in direct mode unless --router)")
    ap.add_argument("--no-panel", action="store_true", help="do not install the VS Code panel (ForemanKit sidebar)")
    ap.add_argument("--skip-claude", action="store_true", help="only venv + package, do not touch ~/.claude")


def report_leftovers(inst: Installer) -> int:
    """Print what is still installed and return how many traces there are."""
    traces = inst.leftovers()
    for trace in traces:
        print(f"  left: {trace}")
    print("No trace of foremankit in Claude Code and VS Code." if not traces else f"{len(traces)} trace(s) left.")
    return len(traces)


def stop_services_safely(inst: Installer, args: argparse.Namespace) -> None:
    """Stop the gateway and llama-server only when nothing points Claude Code at the gateway any more.

    The order matters: the settings are cleaned first. A gateway stopped while ANTHROPIC_BASE_URL still
    targets it leaves the plugin without any model, the cloud included.
    """
    if not args.stop_services:
        return
    blockers = [] if args.dry_run else inst.gateway_references()
    if blockers:
        print("NOT stopping the gateway: Claude Code would lose the connection to the cloud because")
        for blocker in blockers:
            print(f"  still points at the gateway: {blocker}")
        print("Remove those entries (or restart VS Code after fixing them) and run --uninstall --stop-services again.")
        return
    if not inst.stop_services():
        print("No running foremankit gateway or llama-server of this folder.")


def _remove_installed_parts(inst: Installer, py: Path) -> None:
    """Undo the Claude Code and VS Code parts of the install, the same steps as the install, each one reversed."""
    inst.migrate_legacy()   # an install made under the old name "agentkit" is cleaned up as well
    inst.remove_agent_run()
    inst.remove_lead_rules()
    inst.remove_agents()
    inst.install_rules(remove=True)
    inst.register_mcp(py, remove=True)
    inst.install_hooks(py, remove=True)
    inst.install_local_orchestrator(py, remove=True)
    inst.remove_empty_created_files()


def run_uninstall(inst: Installer, args: argparse.Namespace) -> int:
    """Undo everything the installer did: services, agents, rules, MCP, hooks, VS Code, empty files."""
    py = inst.venv_python()
    _remove_installed_parts(inst, py)
    stop_services_safely(inst, args)
    if args.purge:
        inst.purge_state()
    if args.dry_run:
        print("\nDry run: nothing was changed.")
        return 0
    left = report_leftovers(inst)
    print("\nUninstalled from Claude Code and VS Code. Restart VS Code so the plugin drops the gateway settings. "
          "Left on purpose: the venv, the API keys in ~/.config/foremankit/.env and the usage log"
          + ("" if args.purge else "; --restore-original still works (snapshot kept, --purge deletes it)") + ".")
    if not args.stop_services:
        print("The gateway and llama-server, if running, keep running: add --stop-services to stop them.")
    return 1 if left else 0


def run_install(inst: Installer, args: argparse.Namespace) -> None:
    """Install: venv and package, then (unless skipped) the Claude Code parts and the VS Code panel (direct mode)."""
    py = inst.make_venv()
    inst.migrate_legacy()   # moves ~/.config/agentkit (API keys, state) and removes the old entries
    panel = args.local_orchestrator or not (args.skip_claude or args.no_panel)
    if not args.skip_claude or panel:
        # Before the first change, so --restore-original has a baseline; VS Code files only when they can change.
        inst.take_snapshot(VSCODE_TRACKED if panel else ())
    if not args.skip_claude:
        inst.install_agents()
        inst.install_rules()
        inst.register_mcp(py)
        inst.install_hooks(py)
        inst.check_subagent_override()
    if panel:
        inst.install_local_orchestrator(py, router=args.router)
    if args.local_orchestrator:
        inst.ensure_llama_server(args.with_llama)
    inst.install_agent_run(args.agent_run)
    inst.install_lead_rules(args.lead_rules)
    report_keys()
    print(f"\nNext: `{py} -m foremankit.cli status`  (or activate .venv and run `foremankit status`)")


def main() -> int:
    """Entry point: dispatch to check, restore, uninstall or install."""
    args = build_parser().parse_args()
    inst = Installer(args.dry_run)
    if args.status:
        inst.report_status()
        return 0
    if args.check:
        return 1 if report_leftovers(inst) else 0
    if args.restore_original:
        inst.restore_original()
        print("\nRestored the files from before the first install (backups of the replaced files "
              "sit next to them). External registrations were removed too.")
        return 0
    if args.uninstall:
        return run_uninstall(inst, args)
    run_install(inst, args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
