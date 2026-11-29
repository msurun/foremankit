#!/usr/bin/env python3
"""Claude Code PreToolUse hook: stop a local model from repeating a failed tool call and from using the Agent tool.

Only sessions whose last answer came from a local model are checked (`uses_local_model`); cloud sessions pass untouched.
Set FOREMANKIT_LOOP_GUARD=0 to switch the hook off. Any unexpected error ends with exit code 0, so the session never breaks.
"""
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parent))

from session_length_reminder import line_message, read_event, tail_lines, uses_local_model  # noqa: E402

FAILURE_RE = re.compile(r"Exit code [1-9]|Error|Traceback")
RESULT_CHARS = 300
RECENT_CALLS = 3
REPEAT_TEXT = ("loop_guard: you already ran exactly this {tool} call and it failed with: {result}. Running it again will "
               "fail the same way. Change the command or arguments, read the error, or stop and tell the user what "
               "blocks you.")
AGENT_TEXT = ("loop_guard: the Agent tool is blocked in local-model sessions: a sub-agent runs on this same laptop model, not "
              "on the EliteDesk. To hand work off, call the tool mcp__foremankit__delegate with task=\"...\" and "
              "kind=\"quick\" (or bulk_code, hard_code, data_script, summarize) - these are values of `kind`, not agent "
              "types. It is routed to the local lab (EliteDesk Qwen) automatically. For code add verify=\"<check command>\", "
              "verify_target=\"<absolute file path>\", verify_cwd=\"<repo folder>\". Or do the step yourself.")


def call_key(name: Any, tool_input: Any) -> str:
    """Canonical text of one tool call; the `description` field is ignored so re-labelled repeats compare equal."""
    if isinstance(tool_input, dict):
        tool_input = {key: value for key, value in tool_input.items() if key != "description"}
    return json.dumps([name, tool_input], sort_keys=True)


def content_blocks(line: str) -> list[dict]:
    """The dict blocks of the `message.content` list of one transcript line; empty when there are none."""
    content = line_message(line).get("content")
    if not isinstance(content, list):
        return []
    return [block for block in content if isinstance(block, dict)]


def result_text(block: dict) -> str:
    """Plain text of a tool_result block: its content as a string, or the joined text parts of a list."""
    content = block.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(item.get("text", "")) for item in content if isinstance(item, dict))
    return ""


def is_failure(result: dict | None) -> bool:
    """True when a tool_result reports an error (is_error flag, a non-zero exit code, Error or a Traceback)."""
    if result is None:
        return False
    return result.get("is_error") is True or bool(FAILURE_RE.search(result_text(result)))


def past_calls(lines: list[str]) -> list[dict]:
    """The tool calls found in the transcript lines, oldest first, each with its key, result text and failure flag."""
    blocks = [block for line in lines for block in content_blocks(line)]
    calls = [block for block in blocks if block.get("type") == "tool_use"]
    results = {block.get("tool_use_id"): block for block in blocks if block.get("type") == "tool_result"}
    return [_summary(call, results.get(call.get("id"))) for call in calls]


def _summary(call: dict, result: dict | None) -> dict:
    """One call as {key, failed, text} for the repeat check."""
    return {"key": call_key(call.get("name"), call.get("input")), "failed": is_failure(result),
            "text": result_text(result) if result else ""}


def repeat_reason(tool_name: str, tool_input: Any, lines: list[str]) -> str:
    """Denial text when this exact call failed among the last few calls of the transcript; empty string otherwise."""
    key = call_key(tool_name, tool_input)
    for call in past_calls(lines)[-RECENT_CALLS:]:
        if call["key"] == key and call["failed"]:
            return REPEAT_TEXT.format(tool=tool_name, result=call["text"][:RESULT_CHARS])
    return ""


def deny(reason: str) -> None:
    """Print the PreToolUse answer that blocks the tool call with `reason`."""
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                             "permissionDecisionReason": reason}}))


def run() -> int:
    """Read the hook event and deny the call when it is an Agent call or an exact repeat of a failed one."""
    if os.getenv("FOREMANKIT_LOOP_GUARD", "1") == "0":
        return 0
    event = read_event()
    transcript_path = event.get("transcript_path")
    if not transcript_path or not uses_local_model(transcript_path):
        return 0
    tool_name = event.get("tool_name")
    if tool_name == "Agent":
        deny(AGENT_TEXT)
        return 0
    reason = repeat_reason(str(tool_name), event.get("tool_input"), tail_lines(transcript_path))
    if reason:
        deny(reason)
    return 0


def main() -> int:
    """A hook must never break the session: any unexpected error ends silently with exit code 0."""
    try:
        return run()
    except Exception:  # noqa: BLE001 - hook must never break the session
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
