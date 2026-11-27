"""Tests for the LocalRunner and associated utilities in foremankit/agent_local.py.

This module verifies the logic for local-model prompting, file writing, 
sensitivity checks, and router integration.
"""

from pathlib import Path

import pytest

from foremankit.agent_local import (
    LocalRunner,
    build_file_prompt,
    router_ask,
)
from foremankit.agent_runner import RunnerError
from foremankit.records import RouterError, TaskRequest


class FakeAsk:
    """A fake Ask callable for testing purposes."""

    def __init__(self, return_text: str = "answer") -> None:
        self.return_text = return_text
        self.calls: list[str] = []

    def __call__(self, prompt: str) -> str:
        """Record the prompt and return the pre-configured text."""
        self.calls.append(prompt)
        return self.return_text


class FakeRouter:
    """A fake Router for testing router_ask integration."""

    def __init__(self) -> None:
        self.last_request: TaskRequest | None = None

    def run_chain(self, request: TaskRequest) -> dict[str, str]:
        """Record the request and return a dummy result dictionary."""
        self.last_request = request
        return {"_text": "hi"}


def test_build_file_prompt_formatting() -> None:
    """Verify build_file_prompt includes task, target, and content."""
    prompt = build_file_prompt("do task", "file.py", "content")
    assert "do task" in prompt
    assert "file.py" in prompt
    assert "content" in prompt


def test_eligible_sensitivity_levels() -> None:
    """Verify runner eligibility based on sensitivity levels."""
    runner = LocalRunner(FakeAsk())
    assert runner.eligible("internal") is True
    assert runner.eligible("normal") is True
    assert runner.eligible("private") is False
    assert runner.eligible("bogus") is False
    assert LocalRunner(FakeAsk(), max_sensitivity="normal").eligible("internal") is False


def test_run_answer_only_no_target(tmp_path: Path) -> None:
    """Verify answer-only mode returns text without writing files."""
    fake_ask = FakeAsk("hello")
    runner = LocalRunner(fake_ask)
    result = runner.run("prompt", tmp_path, 10.0)

    assert result.reply == "hello"
    assert result.raw == "hello"
    assert len(fake_ask.calls) == 1


def test_run_answer_only_with_input_file(tmp_path: Path) -> None:
    """Verify input_file is appended to the prompt if it exists."""
    input_file = tmp_path / "IN.md"
    input_file.write_text("diff text", encoding="utf-8")
    
    fake_ask = FakeAsk("ok")
    runner = LocalRunner(fake_ask)
    runner.input_file = "IN.md"
    
    runner.run("prompt", tmp_path, 10.0)
    assert "diff text" in fake_ask.calls[0]

    # Test missing file
    fake_ask_2 = FakeAsk("ok")
    runner_2 = LocalRunner(fake_ask_2)
    runner_2.input_file = "MISSING.md"
    runner_2.run("prompt", tmp_path, 10.0)
    assert fake_ask_2.calls[0] == "prompt"


def test_run_file_write_new_file(tmp_path: Path) -> None:
    """Verify writing a new file via a code block in the answer."""
    fake_ask = FakeAsk("target/mod.py\n```python\nx = 1\n```\n")
    runner = LocalRunner(fake_ask, target="pkg/mod.py")
    
    result = runner.run("task", tmp_path, 10.0)
    
    target_path = tmp_path / "pkg/mod.py"
    assert target_path.read_text(encoding="utf-8") == "x = 1\n"
    assert result.reply == "wrote pkg/mod.py"
    assert "the file does not exist yet" in fake_ask.calls[0]


def test_run_file_write_existing_file(tmp_path: Path) -> None:
    """Verify existing file content is included in the prompt."""
    target_path = tmp_path / "mod.py"
    target_path.write_text("old = 0\n", encoding="utf-8")
    
    fake_ask = FakeAsk("mod.py\n```python\nnew = 1\n```\n")
    runner = LocalRunner(fake_ask, target="mod.py")
    
    runner.run("task", tmp_path, 10.0)
    assert "old = 0" in fake_ask.calls[0]


def test_run_file_write_no_code_block(tmp_path: Path) -> None:
    """Verify failure when the model provides no code block."""
    target_path = tmp_path / "mod.py"
    target_path.write_text("original", encoding="utf-8")
    
    fake_ask = FakeAsk("No code here!")
    runner = LocalRunner(fake_ask, target="mod.py")
    
    result = runner.run("task", tmp_path, 10.0)
    
    assert result.exit_code == 1
    assert result.reply.startswith("FAIL")
    assert target_path.read_text(encoding="utf-8") == "original"


def test_target_outside_worktree(tmp_path: Path) -> None:
    """Verify RunnerError is raised for paths outside the worktree."""
    cwd = tmp_path / "wt"
    cwd.mkdir()
    runner = LocalRunner(FakeAsk(), target="../outside.py")
    
    with pytest.raises(RunnerError, match="outside the worktree"):
        runner.run("task", cwd, 10.0)
    
    assert not (tmp_path / "outside.py").exists()


def test_ask_converts_router_error(tmp_path: Path) -> None:
    """Verify RouterError is wrapped in RunnerError."""
    def error_ask(prompt: str) -> str:
        """An ask that fails like an unreachable node."""
        raise RouterError("down")

    runner = LocalRunner(error_ask)
    with pytest.raises(RunnerError, match="local model failed: down"):
        runner.run("task", tmp_path, 10.0)


def test_router_ask_integration() -> None:
    """Verify router_ask correctly constructs and submits requests."""
    router = FakeRouter()
    ask = router_ask(router, sensitivity="internal", node="elitedesk")
    
    answer = ask("q")
    
    assert answer == "hi"
    assert router.last_request is not None
    assert router.last_request.task == "q"
    assert router.last_request.lane == "local"
    assert router.last_request.node == "elitedesk"
    assert router.last_request.sensitivity == "internal"
    assert router.last_request.kind == "bulk_code"
