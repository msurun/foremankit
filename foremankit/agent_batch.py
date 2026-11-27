"""Batch execution engine for topological levels of agent-run tasks.
Runs independent tasks concurrently within per-runner slot and quota limits,
propagating base git branches across dependency chains.
"""
from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from typing import Any

from . import agent_git, agent_quota, agent_switch
from .agent_choice import (
    DEFAULT_ORDER_INTERNAL,
    DEFAULT_ORDER_NORMAL,
    MAX_RUNNER_FAILURES,
    RunnerFacts,
    decide_runner,
)
from .agent_plan import PlanTask, plan_levels
from .agent_run import AgentRunError, AgentRunJob
from .agent_runner import RunnerError


@dataclass(frozen=True)
class BatchContext:
    """Execution context and injected dependencies for running an agent batch plan."""

    project: Path
    plan_dir: Path
    run_one: Callable[[AgentRunJob], dict[str, Any]]
    settings: dict[str, Any]
    state_path: Path
    done: dict[str, dict] = field(default_factory=dict)
    clock: Callable[[], float] = time.time
    review_globs: Sequence[str] = ()
    tracked: Sequence[str] = ()
    disabled_runners: frozenset[str] = frozenset()   # switched off in the panel (agent_switch)
    plan_path: str = ""


@dataclass(frozen=True)
class _TaskPlan:
    """Pre-processed task configuration ready for slot reservation and execution."""

    task: PlanTask
    task_text: str
    runner: str
    base: str
    multi_dep_reason: str


class _BatchState:
    """Encapsulates runtime synchronization and state tracking for a batch run."""

    def __init__(self, context: BatchContext, tasks: Sequence[PlanTask]) -> None:
        self.context = context
        self.quota_lock = threading.Lock()
        self.failures: dict[str, dict[str, int]] = {}
        self.results: dict[str, dict[str, Any]] = {}
        self.semaphores: dict[str, threading.Semaphore] = {}
        self._init_semaphores(tasks)

    def _init_semaphores(self, tasks: Sequence[PlanTask]) -> None:
        """Create one semaphore per runner configured for this batch."""
        # In plain words:
        # Each runner type (e.g. agy, opencode) has its own maximum concurrency limit.
        # We pre-allocate a semaphore for every runner mentioned in the plan or settings.
        configured_runners = set(agent_switch.RUNNERS) | {task.runner for task in tasks if task.runner != "auto"}
        for runner in configured_runners:
            slot_count = agent_quota.slots(self.context.settings, runner)
            if slot_count > 0:
                self.semaphores[runner] = threading.Semaphore(slot_count)

    def get_semaphore(self, runner: str) -> threading.Semaphore:
        """Retrieve or create the concurrency semaphore for a runner."""
        with self.quota_lock:
            if runner not in self.semaphores:
                slot_count = agent_quota.slots(self.context.settings, runner)
                if slot_count == 0:
                    raise ValueError(f"{runner} has max_parallel 0; choose an available runner")
                self.semaphores[runner] = threading.Semaphore(slot_count)
            return self.semaphores[runner]


def run_batch(tasks: Sequence[PlanTask], context: BatchContext) -> dict[str, Any]:
    """Execute a validated batch plan level by level using concurrent worker threads.

    Respects per-runner slot limits and quota boundaries, recording all task outcomes
    in plan order into a JSON-serializable report.
    """
    started_at = context.clock()
    levels = plan_levels(tasks, context.tracked)
    state = _BatchState(context, tasks)
    for level in levels:
        _execute_level(level, state)
    task_reports = [state.results[task.id] for task in tasks]
    report = {"tasks": task_reports, "summary": _build_summary(task_reports),
              "plan": context.plan_path, "project": str(context.project),
              "started_at": started_at, "finished_at": context.clock()}
    save_batch_report(context.state_path, report)
    return report


def save_batch_report(state_path: Path, report: dict) -> None:
    """Publish recent history and the fixed report with unique temporary files and os.replace."""
    # Reuse the quota writer: it closes its unique temporary file before atomic replacement.
    directory = state_path.parent
    agent_quota.save_state(directory / f"batch-{uuid.uuid4().hex}.json", report)
    agent_quota.save_state(directory / "last-batch.json", report)


def _execute_level(level: list[PlanTask], state: _BatchState) -> None:
    """Execute all tasks in a single topological level concurrently."""
    # In plain words:
    # All tasks in this level have independent scopes and satisfied dependencies.
    # We submit them to a thread pool so each runner's tasks can progress concurrently
    # within its allotted semaphore slots. When exiting the with block, the executor
    # shuts down cleanly before any unexpected exception from future.result() propagates.
    with ThreadPoolExecutor(max_workers=max(len(level), 1)) as executor:
        futures = [executor.submit(_execute_task, task, state) for task in level]
        for future in futures:
            task_id, outcome = future.result()
            state.results[task_id] = outcome


def _execute_task(task: PlanTask, state: _BatchState) -> tuple[str, dict[str, Any]]:
    """Prepare and execute a single plan task."""
    if state.context.done.get(task.id, {}).get("status") == "passed":
        return task.id, state.context.done[task.id]
    early_exit, plan = _prepare_task(task, state)
    if early_exit is not None:
        return task.id, early_exit
    assert plan is not None
    return task.id, _run_with_fallback(plan, state)


def _prepare_task(
    task: PlanTask, state: _BatchState
) -> tuple[dict[str, Any] | None, _TaskPlan | None]:
    """Validate dependencies, load task content, and resolve runner."""
    dep_error, base, multi_reason = _check_dependencies(task, state)
    if dep_error is not None:
        return dep_error, None
    text, read_error = _read_task_text(task, state.context.plan_dir)
    if read_error is not None:
        return read_error, None
    assert text is not None
    runner, runner_error = _resolve_runner(task, text, state)
    if runner_error is not None:
        return runner_error, None
    return None, _TaskPlan(task, text, runner, base, multi_reason)


def _check_dependencies(task: PlanTask, state: _BatchState) -> tuple[dict[str, Any] | None, str, str]:
    """Verify that all dependencies passed, returning early skip or base branch details."""
    for dep_id in task.depends_on:
        dep = state.results.get(dep_id, {})
        if dep.get("status") == "waiting":
            entry = _waiting(task, str(dep.get("runner", task.runner)), dep["retry_after"])
            entry["reason"] = f"dependency '{dep_id}' is waiting"
            return entry, "", ""
        dep_entry = state.results.get(dep_id)
        if dep_entry is None or dep_entry.get("status") != "passed":
            reason = f"dependency '{dep_id}' did not pass"
            return _task_entry(task.id, task.runner, "skipped", reason), "", ""
    if not task.depends_on:
        return None, "", ""
    return None, state.results[task.depends_on[0]].get("branch", ""), ""


def _read_task_text(
    task: PlanTask, plan_dir: Path
) -> tuple[str | None, dict[str, Any] | None]:
    """Read task markdown file from plan directory."""
    path = plan_dir / task.task_file
    try:
        return path.read_text(encoding="utf-8"), None
    except (OSError, UnicodeDecodeError) as error:
        entry = _task_entry(task.id, task.runner, "refused", f"cannot read task file: {error}")
        return None, entry


def _resolve_runner(task: PlanTask, text: str, state: _BatchState,
                    exhausted: frozenset[str] = frozenset()) -> tuple[str, dict | None]:
    """Choose an enabled, unpaused runner without revisiting exhausted runners."""
    if task.runner != "auto":
        return task.runner, None
    pauses = _runner_pauses(state)
    unavailable = _unavailable_runners(state) | exhausted | pauses.keys()
    facts = RunnerFacts(task_text=text, sensitivity=task.sensitivity, scope=task.scope, check=task.check,
                        agy_enabled="agy" not in unavailable, codex_enabled="codex" not in unavailable,
                        opencode_enabled="opencode" not in unavailable,
                        **{f"{runner}_failures": count for runner, count
                           in state.failures.get(task.id, {}).items()})
    choice, reasons = decide_runner(facts, state.context.review_globs, state.context.settings.get("auto_order"))
    if choice in ("lead", "queue") and reasons and ("no runner" in reasons[0] or choice == "queue"):
        waiting = _paused_fallback(task, pauses, state)
        if waiting is not None:
            return waiting
    if choice in ("haiku", "lead", "queue", "split", "revise"):
        return choice, _task_entry(task.id, choice, "not_for_runner", reasons[0] if reasons else "")
    return choice, None


def _paused_fallback(
    task: PlanTask, pauses: dict[str, float], state: _BatchState,
) -> tuple[str, dict] | None:
    """Wait only for configured runners still eligible for this task."""
    defaults = {"normal": DEFAULT_ORDER_NORMAL, "internal": DEFAULT_ORDER_INTERNAL}
    allowed = defaults[task.sensitivity]
    configured = state.context.settings.get("auto_order") or {}
    order = configured.get(task.sensitivity, allowed)
    failures = state.failures.get(task.id, {})
    # A pause must not revive a disabled, disallowed, or twice-failed runner.
    candidates = [(until, runner) for runner, until in pauses.items()
                  if runner in allowed and runner in order
                  and runner not in _unavailable_runners(state)
                  and failures.get(runner, 0) < MAX_RUNNER_FAILURES]
    if not candidates:
        return None
    until, runner = min(candidates)
    return runner, _waiting(task, runner, until)


def _runner_pauses(state: _BatchState) -> dict[str, float]:
    """Read currently paused runners while holding the quota lock."""
    with state.quota_lock:
        quota = agent_quota.load_state(state.context.state_path)
        now = state.context.clock()
        info = {runner: agent_quota.pause_info(quota, runner, now) for runner in agent_switch.RUNNERS}
        return {runner: item["until"] for runner, item in info.items() if item["paused"]}


def _unavailable_runners(state: _BatchState) -> frozenset[str]:
    """Exclude zero-capacity runners from both selection and paused fallback."""
    without_slots = frozenset(runner for runner in agent_switch.RUNNERS
                              if agent_quota.slots(state.context.settings, runner) == 0)
    return state.context.disabled_runners | without_slots


def _waiting(task: PlanTask, runner: str, until: float) -> dict:
    """Create a resumable waiting entry with a local retry time."""
    clock = time.strftime("%H:%M", time.localtime(until))
    entry = _task_entry(task.id, runner, "waiting", f"{runner} limit: retry after {clock}")
    entry["retry_after"] = float(until)
    return entry


def _run_with_fallback(plan: _TaskPlan, state: _BatchState) -> dict:
    """Keep a multi-dependency integration base alive across all runner attempts."""
    if len(plan.task.depends_on) < 2:
        return _retry_runners(plan, state)
    dependencies = plan.task.depends_on
    branches = [state.results[dependency].get("branch", "") for dependency in dependencies]
    try:
        with agent_git.integration_base(state.context.project, branches) as base:
            return _retry_runners(replace(plan, base=base), state)
    except agent_git.AgentGitError as error:
        reason = f"cannot integrate dependencies {', '.join(dependencies)}: {error}; resolve before retrying"
        return _task_entry(plan.task.id, plan.runner, "refused", reason)


def _retry_runners(plan: _TaskPlan, state: _BatchState) -> dict:
    """Retry failed auto tasks twice per runner, rerouting usage limits immediately."""
    exhausted: frozenset[str] = frozenset()
    reasons = []
    while True:
        entry = _run_with_slots(plan, state)
        if plan.task.runner != "auto" or entry["status"] not in ("waiting", "failed"):
            entry["reason"] = "; ".join([*reasons, entry.get("reason", "")]).strip("; ")
            return entry
        if entry["status"] == "failed":
            failures = state.failures.setdefault(plan.task.id, {})
            failures[plan.runner] = failures.get(plan.runner, 0) + 1
        else:
            exhausted = exhausted | {plan.runner}
        runner, refusal = _resolve_runner(plan.task, plan.task_text, state, exhausted)
        if refusal is not None or runner in exhausted:
            return refusal if refusal and entry["status"] == "failed" else entry
        if runner != plan.runner:
            cause = "limit" if entry["status"] == "waiting" else "failed twice"
            reasons.append(f"rerouted from {plan.runner} ({cause})")
        plan = replace(plan, runner=runner)


def _run_with_slots(plan: _TaskPlan, state: _BatchState) -> dict[str, Any]:
    """Execute the task within its runner concurrency slot and quota boundaries."""
    # In plain words:
    # A runner (e.g. agy or opencode) can only run a limited number of tasks in parallel.
    # We acquire the runner's semaphore slot, check the quota under lock, and call run_one.
    if plan.runner in state.context.disabled_runners:
        return _task_entry(plan.task.id, plan.runner, "skipped", f"{plan.runner} is switched off in the panel")
    if agent_quota.slots(state.context.settings, plan.runner) == 0:
        return _task_entry(plan.task.id, plan.runner, "skipped", f"{plan.runner} has max_parallel 0")
    semaphore = state.get_semaphore(plan.runner)
    with semaphore:
        quota_rejection = _check_and_record_quota(plan, state)
        if quota_rejection is not None:
            return quota_rejection
        return _dispatch_run(plan, state)


def _check_and_record_quota(plan: _TaskPlan, state: _BatchState) -> dict | None:
    """Check whether runner can start under quota, recording start on success."""
    with state.quota_lock:
        return _update_quota(state.context.state_path, partial(_reserve_run, plan, state))


def _reserve_run(plan: _TaskPlan, state: _BatchState, quota: dict) -> dict | None:
    """Decide and count a start in the same process-locked transaction."""
    runner = plan.runner
    now = state.context.clock()
    allowed, reason = agent_quota.can_start(quota, runner, now, state.context.settings)
    if allowed:
        agent_quota.record_run(quota, runner, now)
        return None
    info = agent_quota.pause_info(quota, runner, now)
    if info["paused"] or "being probed" in reason:
        return _waiting(plan.task, runner, max(info["until"], quota[runner]["probe_until"]))
    return _task_entry(plan.task.id, runner, "skipped", reason)


def _update_quota(path: Path, mutation: Callable) -> Any:
    """Use quota transactions, supporting checkouts predating the shared API."""
    update_state = getattr(agent_quota, "update_state", _legacy_quota_transaction)
    return update_state(path, mutation)


def _legacy_quota_transaction(path: Path, mutation: Callable) -> Any:
    """Serialize older quota modules with the same process lock used by the panel."""
    from .panel import state_lock

    path.parent.mkdir(parents=True, exist_ok=True)
    # The lock covers the decision and publication, never the external runner call.
    with state_lock(path):
        quota = agent_quota.load_state(path)
        result = mutation(quota)
        agent_quota.save_state(path, quota)
        return result


def _dispatch_run(plan: _TaskPlan, state: _BatchState) -> dict[str, Any]:
    """Invoke injected run_one and translate result or AgentRunError into a task entry."""
    job = AgentRunJob(
        task=plan.task_text,
        project=state.context.project,
        scope=plan.task.scope,
        check=plan.task.check,
        runner=plan.runner,
        model=plan.task.model,
        sensitivity=plan.task.sensitivity,
        base=plan.base,
        target=plan.task.target,
    )
    try:
        report = state.context.run_one(job)
    except AgentRunError as error:
        return _handle_run_error(plan, error, state)
    return _handle_run_report(plan, report, state)


def _handle_run_error(plan: _TaskPlan, error: AgentRunError, state: _BatchState) -> dict[str, Any]:
    """Keep local refusals distinct from usage limits reported by the runner."""
    message = str(error)
    # Refusal text may include task commands or paths containing usage-limit wording.
    if isinstance(error.__cause__, RunnerError) and agent_quota.is_quota_error(message):
        until = _record_exhaustion(plan.runner, message, state)
        return _waiting(plan.task, plan.runner, until)
    _record_healthy(plan.runner, state)
    return _task_entry(plan.task.id, plan.runner, "refused", message)


def _handle_run_report(
    plan: _TaskPlan, report: dict[str, Any], state: _BatchState
) -> dict[str, Any]:
    """Process normal completion report from run_one."""
    reply = str(report.get("agent_reply") or "")
    if _refused_by_limit(report, reply):
        until = _record_exhaustion(plan.runner, reply, state)
        return _waiting(plan.task, plan.runner, until)
    _record_healthy(plan.runner, state)
    passed = bool(report.get("passed"))
    status = "passed" if passed else "failed"
    entry = _run_entry(plan.task.id, plan.runner, status, report)
    if plan.multi_dep_reason:
        entry["reason"] = plan.multi_dep_reason
    return entry


def _refused_by_limit(report: dict[str, Any], reply: str) -> bool:
    """A usage-limit refusal is a failed run that changed nothing: a failed check whose reply merely mentions a quota
    (the task may be about quotas) is an ordinary failure and must not pause the runner."""
    return not report.get("passed") and not report.get("files") and agent_quota.is_quota_error(reply)


def _record_exhaustion(runner: str, message: str, state: _BatchState) -> float:
    """Record runner quota error and save updated state under lock."""
    hit = agent_quota.LimitHit(runner, state.context.clock(), message)
    with state.quota_lock:
        return _update_quota(state.context.state_path,
                             lambda quota: agent_quota.record_quota_error(
                                 quota, hit, state.context.settings))


def _record_healthy(runner: str, state: _BatchState) -> None:
    """Clear recovery strikes in freshly loaded, process-locked state."""
    with state.quota_lock:
        _update_quota(state.context.state_path,
                      lambda quota: agent_quota.record_success(quota, runner))


def _task_entry(task_id: str, runner: str, status: str, reason: str = "") -> dict[str, Any]:
    """Create a task entry with empty branch and files."""
    return {
        "id": task_id,
        "runner": runner,
        "status": status,
        "branch": "",
        "files": [],
        "reason": reason,
        "retry_after": None,
    }


def _run_entry(
    task_id: str, runner: str, status: str, report: dict[str, Any]
) -> dict[str, Any]:
    """Create a task entry from a run_one execution report."""
    reason = str(report.get("agent_reply") or "") if status == "quota_exhausted" else ""
    return {
        "id": task_id,
        "runner": runner,
        "status": status,
        "branch": str(report.get("branch") or ""),
        "files": list(report.get("files") or []),
        "reason": reason,
        "retry_after": None,
        "passed": status == "passed",
        "run_id": str(report.get("run_id") or ""),
        "model": str(report.get("model") or ""),
        "sensitivity": report.get("sensitivity", "internal"),
        "review_required": bool(report.get("review_required")),
        "review_paths": list(report.get("review_paths") or []),
        "conventions_issues": list(report.get("conventions_issues") or []),
    }


def _build_summary(task_reports: Sequence[dict[str, Any]]) -> dict[str, int]:
    """Calculate aggregate task status counts."""
    statuses = [entry["status"] for entry in task_reports]
    return {
        "waiting": statuses.count("waiting"),
        "passed": statuses.count("passed"),
        "failed": statuses.count("failed"),
        "refused": statuses.count("refused"),
        "quota_exhausted": statuses.count("quota_exhausted"),
        "skipped": statuses.count("skipped"),
        "not_for_runner": statuses.count("not_for_runner"),
    }
