"""Verify design-review safety scenarios through local agent workflows.
Real temporary repositories and spawned workers expose rollback and locking regressions.
"""
from __future__ import annotations

import multiprocessing
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from foremankit import agent_ask, agent_lock, agent_merge, agent_quota, agent_review
from foremankit.agent_batch import BatchContext, run_batch
from foremankit.agent_plan import PlanTask
from foremankit.agent_run import AgentRunError
from foremankit.agent_runner import RunnerResult
from foremankit.state import StateStore

PROCESS_COUNT = 3
UPDATES_PER_PROCESS = 30
PROCESS_TIMEOUT_S = 15  # Shared deadline keeps every multiprocessing scenario below 20 seconds.
LOCK_WAIT_S = 2
OWNER_CONTENT = "owner bytes\n"
SECRET_CONTENT = "SYNTHETIC_SECRET_DO_NOT_DISCLOSE"
AGENT_BRANCH = "agent-run/verification"
PROVIDER_MESSAGES = (
    "You've hit your usage limit. Try again at 18:49",
    "429 Too Many Requests", "Free usage limit reached", "RESOURCE_EXHAUSTED",
    "rate limit exceeded",
)


def _git(project: Path, *arguments: str) -> str:
    """Run local Git commands with errors and output retained for diagnosis."""
    return subprocess.run(["git", *arguments], cwd=project, check=True,
                          capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repository(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Build a committed owner checkout and isolate all lock and quota files."""
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(agent_quota, "state_path", lambda: tmp_path / "review-quota.json")
    project = tmp_path / "repository"
    project.mkdir()
    _git(project, "init", "-q", "-b", "main")
    _git(project, "config", "user.name", "Verification")
    _git(project, "config", "user.email", "verification@example.invalid")
    (project / "module.py").write_text(OWNER_CONTENT, encoding="utf-8")
    (project / ".gitignore").write_text(".env\n", encoding="utf-8")
    _git(project, "add", ".")
    _git(project, "commit", "-qm", "owner baseline")
    return project


@dataclass
class FakeRunner:
    """Perform one injected local action without invoking any model."""

    action: Callable[[Path], Any]
    name: str = "codex"
    model: str = "fake"
    calls: list[str] = field(default_factory=list)

    def eligible(self, sensitivity: str) -> bool:
        """Restrict this reviewer to normal data."""
        return sensitivity == "normal"

    def run(self, prompt: str, cwd: Path, timeout: float) -> RunnerResult:
        """Record disclosure and execute the simulated agent action."""
        self.calls.append(prompt)
        self.action(cwd)
        return RunnerResult("[]")


def _ask(project: Path, action: Callable[[Path], Any]) -> dict:
    """Ask the public API with an intentionally misbehaving runner."""
    return agent_ask.ask(agent_ask.AskJob("Explain module.py", project, "codex"),
                         runner=FakeRunner(action))


def _write_secret(project: Path) -> None:
    """Change an ignored sensitive file without returning its contents."""
    (project / ".env").write_text(SECRET_CONTENT, encoding="utf-8")


def test_ask_detects_ignored_secrets_without_disclosing_content(repository: Path) -> None:
    """Sensitive bytes must never enter the serialized result."""
    (repository / ".env").write_text("original secret", encoding="utf-8")
    result = _ask(repository, _write_secret)
    assert not result["ok"]
    assert ".env" in result["modified_files"]
    assert SECRET_CONTENT not in str(result)
    assert "original secret" not in str(result)


def test_ask_restores_head_and_staged_owner_changes_after_a_commit(repository: Path) -> None:
    """An agent commit must preserve the owner's original staging layer."""
    original_head = _git(repository, "rev-parse", "HEAD")
    (repository / "module.py").write_text("staged owner\n", encoding="utf-8")
    _git(repository, "add", "module.py")
    (repository / "module.py").write_text("unstaged owner\n", encoding="utf-8")
    result = _ask(repository, lambda project: _git(project, "commit", "-qm", "unauthorized"))
    assert not result["ok"]
    assert _git(repository, "rev-parse", "HEAD") == original_head
    assert _git(repository, "show", ":module.py") == "staged owner"
    assert (repository / "module.py").read_text(encoding="utf-8") == "unstaged owner\n"


def _replace_file_with_directory(project: Path) -> None:
    """Create a child that must disappear before its parent file can return."""
    target = project / "module.py"
    target.unlink()
    target.mkdir()
    (target / "child.txt").write_text("agent", encoding="utf-8")


def test_ask_restores_a_tracked_file_replaced_by_a_directory(repository: Path) -> None:
    """Rollback must remove children before restoring the tracked parent."""
    result = _ask(repository, _replace_file_with_directory)
    assert not result["ok"]
    assert (repository / "module.py").read_text(encoding="utf-8") == OWNER_CONTENT
    assert _git(repository, "status", "--porcelain") == ""


def _edit_read_only_file(project: Path) -> None:
    """Simulate a runner leaving the Windows read-only attribute enabled."""
    target = project / "module.py"
    target.write_text("agent edit", encoding="utf-8")
    target.chmod(stat.S_IREAD)


def test_ask_rolls_back_an_edit_left_read_only(repository: Path) -> None:
    """Restoration must clear the attribute before replacing the file."""
    original_mode = (repository / "module.py").stat().st_mode
    result = _ask(repository, _edit_read_only_file)
    assert not result["ok"]
    assert "rollback failed" not in result["error"]
    assert (repository / "module.py").read_text(encoding="utf-8") == OWNER_CONTENT
    assert (repository / "module.py").stat().st_mode == original_mode


def _increment_counter(state: dict) -> None:
    """Widen the race between reading and publishing a counter."""
    previous_count = state.get("count", 0)
    time.sleep(0.001)
    state["count"] = previous_count + 1


def _update_in_worker(path: Path, storage: str, start: Any, temporary: str) -> None:
    """Use spawn-safe imports and the same private lock directory as the parent."""
    tempfile.tempdir = temporary
    update = StateStore(path).update if storage == "store" else partial(agent_quota.update_state, path)
    if not start.wait(PROCESS_TIMEOUT_S):
        raise TimeoutError("Release the worker start gate before its deadline")
    for i in range(UPDATES_PER_PROCESS):
        update(_increment_counter)


def _reap_workers(workers: list) -> None:
    """Always stop and reap workers, even after a failed deadline assertion."""
    for worker in workers:
        if worker.is_alive():
            worker.terminate()
        worker.join(LOCK_WAIT_S)
        worker.close()


def _run_contending_workers(path: Path, storage: str) -> None:
    """Release three independent clients together and enforce one shared deadline."""
    context = multiprocessing.get_context("spawn")
    start = context.Event()
    workers = [context.Process(target=_update_in_worker,
               args=(path, storage, start, tempfile.gettempdir())) for i in range(PROCESS_COUNT)]
    deadline = time.monotonic() + PROCESS_TIMEOUT_S
    try:
        for worker in workers:
            worker.start()
        start.set()
        for worker in workers:
            worker.join(max(0, deadline - time.monotonic()))
            assert worker.exitcode == 0, "Worker failed or exceeded the shared deadline"
    finally:
        _reap_workers(workers)


@pytest.mark.parametrize("storage", ["store", "quota"])
def test_process_updates_preserve_every_increment(repository: Path, storage: str) -> None:
    """Each backend must serialize 3 times 30 complete read-modify-write updates."""
    path = repository.parent / f"{storage}.json"
    started = time.monotonic()
    _run_contending_workers(path, storage)
    assert StateStore(path).load() == {"count": PROCESS_COUNT * UPDATES_PER_PROCESS}
    assert time.monotonic() - started < PROCESS_TIMEOUT_S


def _hold_lock_in_worker(project: Path, entered: Any, temporary: str) -> None:
    """Leave a real lock file behind when the parent terminates this process."""
    tempfile.tempdir = temporary
    with agent_lock.git_lock(project):
        entered.set()
        time.sleep(PROCESS_TIMEOUT_S)


def _kill_lock_owner(project: Path) -> int:
    """Wait until a child owns the lock, kill it, and retain its dead PID."""
    context = multiprocessing.get_context("spawn")
    entered = context.Event()
    worker = context.Process(target=_hold_lock_in_worker,
                             args=(project, entered, tempfile.gettempdir()))
    worker.start()
    try:
        assert entered.wait(PROCESS_TIMEOUT_S / 2)
        owner_pid = worker.pid
        worker.terminate()
        worker.join(LOCK_WAIT_S)
        assert not worker.is_alive()
        return owner_pid
    finally:
        _reap_workers([worker])


def test_a_killed_lock_owner_does_not_block_the_next_acquire(repository: Path) -> None:
    """A fresh lock with a dead PID must recover without waiting for age expiry."""
    started = time.monotonic()
    owner_pid = _kill_lock_owner(repository)
    lock_file = agent_lock.lock_path(repository)
    assert lock_file.read_text(encoding="utf-8") == str(owner_pid)
    assert time.time() - lock_file.stat().st_mtime < agent_lock.MAX_AGE_S
    with agent_lock.git_lock(repository, wait_s=LOCK_WAIT_S):
        assert lock_file.exists()
    assert not lock_file.exists()
    assert time.monotonic() - started < PROCESS_TIMEOUT_S


def _make_agent_branch(project: Path) -> dict:
    """Create a genuine patch branch and return its author report."""
    _git(project, "checkout", "-qb", AGENT_BRANCH)
    (project / "module.py").write_text("agent patch\n", encoding="utf-8")
    _git(project, "commit", "-qam", "agent patch")
    _git(project, "checkout", "-q", "main")
    return {"passed": True, "branch": AGENT_BRANCH, "runner": "agy", "files": ["module.py"]}


def _run_task(project: Path, run_one: Callable, sensitivity: str = "normal") -> tuple[dict, dict]:
    """Dispatch one pinned task and return its entry and isolated quota state."""
    task_file = project.parent / "task.md"
    task_file.write_text("Explain the requested change", encoding="utf-8")
    quota_path = project.parent / "batch-quota.json"
    context = BatchContext(project, project.parent, run_one, {}, quota_path)
    task = PlanTask(id="verification", task_file=task_file.name, scope=("module.py",),
                    check="pytest", runner="agy", sensitivity=sensitivity)
    entry = run_batch([task], context)["tasks"][0]
    return entry, agent_quota.load_state(quota_path)


def test_internal_batch_data_never_reaches_a_normal_only_reviewer(repository: Path) -> None:
    """Carry the internal boundary from batch output into reviewer selection."""
    report = {**_make_agent_branch(repository), "sensitivity": "internal"}
    entry, _ = _run_task(repository, lambda job: report, "internal")
    reviewer = FakeRunner(lambda project: None)
    result = agent_review.review(agent_review.ReviewJob(entry, repository),
                                 runners={"codex": reviewer}, config={})
    assert entry["sensitivity"] == "internal"
    assert result["status"] == "skipped" and result["reason"]
    assert reviewer.calls == []


def test_old_reports_without_sensitivity_fail_closed(repository: Path) -> None:
    """Legacy report files must not disclose their diff to a normal-only reviewer."""
    import json

    report_path = repository.parent / "legacy-report.json"
    report_path.write_text(json.dumps(_make_agent_branch(repository)), encoding="utf-8")
    reviewer = FakeRunner(lambda project: None)
    result = agent_review.review(agent_review.ReviewJob(str(report_path), repository),
                                 runners={"codex": reviewer}, config={})
    assert result["status"] == "skipped" and result["reason"]
    assert reviewer.calls == []


def _fail_recheck(project: Path) -> tuple[bool, str]:
    """Run a failing command after deliberately replacing Git's mutable recovery ref."""
    _git(project, "update-ref", "ORIG_HEAD", "HEAD")
    completed = subprocess.run([sys.executable, "-c", "raise SystemExit(1)"], cwd=project,
                               capture_output=True, text=True, check=False)
    return completed.returncode == 0, "verification command failed"


def test_failed_merge_recheck_names_the_recorded_owner_commit(repository: Path) -> None:
    """Recovery guidance must survive ORIG_HEAD changing during the recheck."""
    report = _make_agent_branch(repository)
    previous_head = _git(repository, "rev-parse", "HEAD")
    result = agent_merge.merge_branch(repository, report,
              agent_merge.MergeOptions(recheck=partial(_fail_recheck, repository)))
    assert result["status"] == "check_failed_after_merge"
    assert f"git reset --hard {previous_head}" in result["detail"]
    assert "ORIG_HEAD" not in result["detail"]
    assert _git(repository, "rev-parse", "ORIG_HEAD") != previous_head
    assert _git(repository, "rev-parse", "HEAD") == result["merge_commit"]


@pytest.mark.parametrize("message", PROVIDER_MESSAGES)
def test_real_provider_limit_messages_pause_the_runner(repository: Path, message: str) -> None:
    """Provider refusals without file changes must reserve a future retry time."""
    entry, quota = _run_task(repository, lambda job: {
        "passed": False, "files": [], "agent_reply": message})
    assert entry["status"] == "waiting"
    assert quota["agy"]["paused_until"] > time.time()
    assert quota["agy"]["strikes"] == 1


@pytest.mark.parametrize("message", ["The quota tests failed", "All approaches exhausted"])
def test_ordinary_failed_replies_do_not_pause_the_runner(repository: Path, message: str) -> None:
    """Domain discussion alone must not become a provider cooldown."""
    entry, quota = _run_task(repository, lambda job: {
        "passed": False, "files": [], "agent_reply": message})
    assert entry["status"] == "failed"
    assert quota["agy"]["paused_until"] == 0


def _refuse_check(message: str, job: Any) -> dict:
    """Refuse locally before a provider can emit any limit response."""
    raise AgentRunError(f"command not allowed: python {message}.py --usage limit")


@pytest.mark.parametrize("message", ["quota", "exhausted"])
def test_refused_check_commands_do_not_pause_the_runner(repository: Path, message: str) -> None:
    """Even explicit limit wording in a rejected command stays a local refusal."""
    entry, quota = _run_task(repository, partial(_refuse_check, message))
    assert entry["status"] == "refused"
    assert "command not allowed" in entry["reason"]
    assert quota["agy"]["paused_until"] == 0
