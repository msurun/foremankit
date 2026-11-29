#!/usr/bin/env python3
"""Pytest tests for hooks/loop_guard.py."""
import json
import os
import subprocess
import sys
from pathlib import Path

LOCAL_MODEL = "qwen3.6-coder"
CLOUD_MODEL = "claude-sonnet-5"
FAILED = ("ls: cannot access 'x': No such file", True)
OK = ("done", False)


def write_session(path: Path, model: str, calls: list, results: dict) -> Path:
    """Write a JSONL transcript: each (id, name, input) is one assistant tool_use, answered by results[id] = (text, is_error)."""
    lines = []
    for call_id, name, tool_input in calls:
        block = {"type": "tool_use", "id": call_id, "name": name, "input": tool_input}
        lines.append(json.dumps({"type": "assistant", "message": {"model": model, "role": "assistant", "content": [block]}}))
        text, is_error = results[call_id]
        result = {"type": "tool_result", "tool_use_id": call_id, "content": text, "is_error": is_error}
        lines.append(json.dumps({"type": "user", "message": {"role": "user", "content": [result]}}))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def run_guard(event: object, extra_env: dict | None = None) -> tuple[str, int]:
    """Run the hook as a subprocess with the event on stdin; return (stdout, exit code)."""
    hook_path = Path(__file__).parent.parent / "hooks" / "loop_guard.py"
    payload = event if isinstance(event, str) else json.dumps(event)
    env = {key: value for key, value in os.environ.items() if key != "FOREMANKIT_LOOP_GUARD"}
    env.update(extra_env or {})
    result = subprocess.run([sys.executable, str(hook_path)], input=payload, capture_output=True, text=True,
                            env=env, check=False)
    return result.stdout, result.returncode


def bash_event(transcript: Path, command: str) -> dict:
    """PreToolUse event for a Bash call with `command`."""
    return {"hook_event_name": "PreToolUse", "session_id": "s1", "transcript_path": str(transcript),
            "tool_name": "Bash", "tool_input": {"command": command}}


def denied(stdout: str) -> bool:
    """True when the hook output is a PreToolUse deny answer."""
    answer = json.loads(stdout)["hookSpecificOutput"]
    return answer["permissionDecision"] == "deny"


def test_cloud_session_is_never_checked(tmp_path: Path) -> None:
    transcript = write_session(tmp_path / "t.jsonl", CLOUD_MODEL, [("1", "Bash", {"command": "x"})], {"1": FAILED})
    stdout, code = run_guard(bash_event(transcript, "x"))
    assert stdout == "" and code == 0


def test_local_identical_failed_call_is_denied(tmp_path: Path) -> None:
    transcript = write_session(tmp_path / "t.jsonl", LOCAL_MODEL, [("1", "Bash", {"command": "x"})], {"1": FAILED})
    stdout, code = run_guard(bash_event(transcript, "x"))
    assert denied(stdout) and "already ran exactly this Bash call" in stdout and code == 0


def test_local_identical_successful_call_is_allowed(tmp_path: Path) -> None:
    transcript = write_session(tmp_path / "t.jsonl", LOCAL_MODEL, [("1", "Bash", {"command": "x"})], {"1": OK})
    stdout, code = run_guard(bash_event(transcript, "x"))
    assert stdout == "" and code == 0


def test_local_same_tool_with_different_input_is_allowed(tmp_path: Path) -> None:
    transcript = write_session(tmp_path / "t.jsonl", LOCAL_MODEL, [("1", "Bash", {"command": "x"})], {"1": FAILED})
    stdout, code = run_guard(bash_event(transcript, "y"))
    assert stdout == "" and code == 0


def test_local_repeat_with_different_description_is_denied(tmp_path: Path) -> None:
    transcript = write_session(tmp_path / "t.jsonl", LOCAL_MODEL, [("1", "Bash", {"command": "X", "description": "a"})],
                               {"1": FAILED})
    event = {"hook_event_name": "PreToolUse", "session_id": "s1", "transcript_path": str(transcript),
             "tool_name": "Bash", "tool_input": {"command": "X", "description": "b"}}
    stdout, code = run_guard(event)
    assert denied(stdout) and code == 0


def test_local_agent_call_is_denied(tmp_path: Path) -> None:
    transcript = write_session(tmp_path / "t.jsonl", LOCAL_MODEL, [("1", "Bash", {"command": "ls"})], {"1": OK})
    event = {"hook_event_name": "PreToolUse", "session_id": "s1", "transcript_path": str(transcript),
             "tool_name": "Agent", "tool_input": {"prompt": "do it"}}
    stdout, code = run_guard(event)
    assert denied(stdout) and "the Agent tool is blocked" in stdout and code == 0


def test_env_switch_off_allows_everything(tmp_path: Path) -> None:
    transcript = write_session(tmp_path / "t.jsonl", LOCAL_MODEL, [("1", "Bash", {"command": "x"})], {"1": FAILED})
    stdout, code = run_guard(bash_event(transcript, "x"), {"FOREMANKIT_LOOP_GUARD": "0"})
    assert stdout == "" and code == 0


def test_broken_transcript_path_is_allowed(tmp_path: Path) -> None:
    stdout, code = run_guard(bash_event(tmp_path / "missing.jsonl", "x"))
    assert stdout == "" and code == 0
