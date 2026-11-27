"""`runner: local` for agent-run and agent-review: a local-LLM node writes ONE target file inside the agent-run worktree (or, without a target, just answers, e.g. a first-pass review). It avoids opencode, whose own system prompt fills most of a local model's 64k context: the node gets the task and the current file only.

The node is wired to the router through an `Ask` callable, so the same
:class:`LocalRunner` serves both agent-run (writes a file) and agent-review
(answers only, no target).
"""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from . import netguard
from .agent_runner import RunnerError, RunnerResult
from .nodes import LEVELS
from .records import RouterError, TaskRequest
from .verify import extract_code

if TYPE_CHECKING:
    from .router import Router

# ask(prompt) -> answer text; bound to a router + sensitivity at construction.
Ask = Callable[[str], str]

PROMPT_TEMPLATE = (
    "{task}\n\nWrite the complete new content of `{target}` and return it as ONE fenced code block preceded by the line "
    "`{target}`. Return only that file.\n\nCurrent content of `{target}`:\n\n```\n{current}\n```\n"
)


def build_file_prompt(task: str, target: str, current: str) -> str:
    """Build the file-write prompt for a local model.

    Returns the formatted prompt. When `current` is empty, a placeholder is
    shown so the model knows the file does not exist yet.
    """
    if not current:
        current = "(the file does not exist yet)"
    return PROMPT_TEMPLATE.format(task=task, target=target, current=current)


def router_ask(router: Router, sensitivity: str, node: str = "") -> Ask:
    """Return an `Ask` callable bound to `router`, `sensitivity` and `node`.

    The returned callable submits a bulk_code local-lane request and returns
    the `_text` answer, raising `RouterError` on router failures.
    """

    def ask(prompt: str) -> str:
        """Submit `prompt` to the router and return the `_text` answer."""
        request = TaskRequest(prompt, "bulk_code", sensitivity, lane="local", node=node)
        result = router.run_chain(request)
        return result["_text"]

    return ask


class LocalRunner:
    """Local-model runner that either writes one target file or answers only.

    When `target` is empty the runner just returns the model's reply.
    Otherwise it writes the fenced code block of the reply into the worktree.
    """

    name = "local"
    input_file = ""        # answer-only mode: a file of the run folder appended to the prompt (agent-review input)

    def __init__(
        self,
        ask: Ask,
        target: str = "",
        model: str = "llm",
        max_sensitivity: str = "internal",
    ) -> None:
        """Store the ask callable and runner configuration."""
        self.ask = ask
        self.target = target
        self.model = model
        self.max_sensitivity = max_sensitivity

    def eligible(self, sensitivity: str) -> bool:
        """Return whether this runner may be used for `sensitivity`.

        Always `False` for "private" or for any value not in `LEVELS`.
        Otherwise the requested level must not exceed `max_sensitivity`.
        """
        if sensitivity == "private" or sensitivity not in LEVELS:
            return False
        return LEVELS.index(sensitivity) <= LEVELS.index(self.max_sensitivity)

    def run(self, prompt: str, cwd: Path, timeout: float) -> RunnerResult:
        """Execute the local model for `prompt` in worktree `cwd`.

        `timeout` is accepted for interface compatibility; the router has its
        own timeouts. Returns a `RunnerResult` whose `reply` is either the
        answer text (no target) or a short success message (target written).
        """
        if not self.target:
            return self._run_answer_only(prompt, cwd)
        return self._run_file_write(prompt, cwd)

    def _run_answer_only(self, prompt: str, cwd: Path) -> RunnerResult:
        """Answer `prompt` (plus the input file, when set and present) without writing anything."""
        source = cwd / self.input_file if self.input_file else None
        if source is not None and source.is_file():
            content = source.read_text(encoding="utf-8")
            prompt = f"{prompt}\n\nContent of {self.input_file}:\n\n{content}"
        answer = self._ask(prompt)
        return RunnerResult(reply=answer, raw=answer)

    def _run_file_write(self, prompt: str, cwd: Path) -> RunnerResult:
        """Ask for the whole target file and write the code block of the answer into the worktree."""
        path = self._target_path(cwd)
        current = path.read_text(encoding="utf-8") if path.is_file() else ""
        answer = self._ask(build_file_prompt(prompt, self.target, current))
        code = extract_code(answer, self.target)
        if code is None:
            return self._fail_no_code(answer)
        self._write_file(path, code)
        return RunnerResult(reply=f"wrote {self.target}", raw=answer)

    def _fail_no_code(self, answer: str) -> RunnerResult:
        """The failed result when the answer has no code block."""
        return RunnerResult(
            reply="FAIL the local model returned no code block", exit_code=1, raw=answer
        )

    def _write_file(self, path: Path, code: str) -> None:
        """Write `code` with LF line endings, creating folders as needed."""
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(code, encoding="utf-8", newline="\n")

    def _target_path(self, cwd: Path) -> Path:
        """Resolve `self.target` inside `cwd`, rejecting paths outside the worktree."""
        path = (cwd / self.target).resolve()
        if Path(self.target).is_absolute() or cwd.resolve() not in path.parents:
            raise RunnerError(f"target {self.target!r} is outside the worktree")
        return path

    def _ask(self, prompt: str) -> str:
        """Call the bound ask, converting router errors to `RunnerError`."""
        try:
            return self.ask(prompt)
        except (RouterError, netguard.PrivacyError) as error:
            raise RunnerError(f"local model failed: {error}") from error
