"""foremankit local-queue: feed task files to the free local-LLM nodes in parallel (one task per node slot at a time),
check each answer, and keep a resumable JSON report.
Runs alongside agent-run and delegate: its only lock is its own."""
from __future__ import annotations

import json
import os
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from .local_queue_tasks import QueueTask

TAIL_CHARS = 3000

RunTask = Callable[[QueueTask, str], dict[str, Any]]


class QueueNode(Protocol):
    """A local-LLM node as the queue sees it (foremankit.nodes.Node fits)."""
    name: str

    def accepts(self, sensitivity: str) -> bool:
        """Whether this node may handle a task with the given sensitivity level."""
        ...


@dataclass
class QueueOptions:
    """Where the report lives, whether failed tasks run again, tries per task and parallel tasks per node."""
    report_path: Path
    retry_failed: bool = False
    max_tries: int = 2
    slots: Mapping[str, int] = field(default_factory=dict)


def load_report(path: Path) -> dict[str, Any]:
    """Return the report dict at *path*; a fresh empty report when the file is missing or unreadable."""
    try:
        raw = path.read_text(encoding="utf-8")
        report = json.loads(raw)
    except (OSError, json.JSONDecodeError):
        return {"tasks": {}}
    if not isinstance(report, dict):
        return {"tasks": {}}
    report.setdefault("tasks", {})
    if not isinstance(report["tasks"], dict):
        report["tasks"] = {}
    return report


def save_report(path: Path, report: dict[str, Any]) -> None:
    """Atomically write *report* as indented JSON to *path*."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def is_done(task: QueueTask, report: dict[str, Any], retry_failed: bool) -> bool:
    """True when the report already has a final entry for *task* and the task does not need a retry."""
    entry = report.get("tasks", {}).get(task.name)
    if entry is None or entry.get("digest") != task.digest:
        return False
    status = entry.get("status")
    if status == "passed":
        return True
    return bool(not retry_failed and status in ("failed", "error", "refused"))


def can_take(node: QueueNode, task: QueueTask) -> bool:
    """True when *node* may run *task* (sensitivity OK and node match)."""
    return node.accepts(task.sensitivity) and task.node in ("", node.name)


def target_key(task: QueueTask) -> str:
    """POSIX path that identifies the file a task writes; two tasks sharing a key must not run together."""
    return (Path(task.verify_cwd or ".") / task.target).as_posix()


class LocalQueue:
    """Run a batch of QueueTask items across local nodes, one task per slot at a time."""

    def __init__(
        self,
        nodes: Sequence[QueueNode],
        run_task: RunTask,
        options: QueueOptions,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.nodes = list(nodes)
        self.run_task = run_task
        self.options = options
        self.clock = clock
        self.report: dict[str, Any] = {"tasks": {}}
        self.pending: list[QueueTask] = []
        self.tries: dict[str, list[str]] = {}
        self.running_targets: set[str] = set()
        self.in_flight = 0
        self.cond = threading.Condition()

    def run(self, tasks: Sequence[QueueTask]) -> dict[str, Any]:
        """Dispatch *tasks* to the free node slots, return the final report."""
        self.report = load_report(self.options.report_path)
        self.pending = self._initial_pending(tasks)
        self.tries = {}
        self.running_targets = set()
        self.in_flight = 0
        threads = self._spawn_threads()
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.report["summary"] = self._summarize()
        save_report(self.options.report_path, self.report)
        return self.report

    def _spawn_threads(self) -> list[threading.Thread]:
        """One thread per node slot."""
        threads: list[threading.Thread] = []
        for node in self.nodes:
            for _ in range(self._slots_for(node.name)):
                threads.append(threading.Thread(target=self._worker, args=(node,), daemon=True))
        return threads

    def _slots_for(self, node_name: str) -> int:
        """Parallel tasks for this node (options.slots; missing = 1)."""
        slots = self.options.slots.get(node_name)
        return 1 if slots is None else slots

    def _initial_pending(self, tasks: Sequence[QueueTask]) -> list[QueueTask]:
        """Tasks still to run; those no node may take are recorded as refused."""
        pending: list[QueueTask] = []
        for task in tasks:
            if is_done(task, self.report, self.options.retry_failed):
                continue
            if not self._any_node_can_take(task):
                self._mark_refused(task)
            else:
                pending.append(task)
        return pending

    def _any_node_can_take(self, task: QueueTask) -> bool:
        """Whether any node with a slot may run `task`."""
        for node in self.nodes:
            if self._slots_for(node.name) > 0 and can_take(node, task):
                return True
        return False

    def _mark_refused(self, task: QueueTask) -> None:
        """Record that no listed node may run `task`."""
        self.report["tasks"][task.name] = {
            "status": "refused",
            "node": "",
            "target": task.target,
            "digest": task.digest,
            "tries": [],
            "files_written": [],
            "output_tail": "no listed node accepts this task (sensitivity/node)",
            "result_path": "",
            "seconds": 0,
            "finished_at": datetime.now().isoformat(timespec="seconds"),
        }

    def _worker(self, node: QueueNode) -> None:
        """One slot of `node`: run tasks until none is left for it."""
        while True:
            task = self._next(node)
            if task is None:
                return
            outcome = self._attempt(task, node)
            self._finish(task, node, outcome)

    def _next(self, node: QueueNode) -> QueueTask | None:
        """The next task for `node`, waiting while others are running; None when the queue is done for it."""
        with self.cond:
            while True:
                task = self._pick(node)
                if task is not None:
                    self._claim(task, node)
                    return task
                if self.in_flight == 0 and not self._this_node_may_progress(node):
                    self.cond.notify_all()
                    return None
                self.cond.wait(timeout=1.0)

    def _claim(self, task: QueueTask, node: QueueNode) -> None:
        """Take `task` off the queue for `node` (called with the lock held)."""
        self.pending.remove(task)
        self.running_targets.add(target_key(task))
        self.tries.setdefault(task.name, []).append(node.name)
        self.in_flight += 1

    def _pick(self, node: QueueNode) -> QueueTask | None:
        """The first queued task `node` may run now: allowed, not tried by it yet, its target not being written."""
        for task in self.pending:
            if not can_take(node, task):
                continue
            if node.name in self.tries.get(task.name, []):
                continue
            if target_key(task) in self.running_targets:
                continue
            return task
        return None

    def _this_node_may_progress(self, node: QueueNode) -> bool:
        """Whether a queued task is still allowed for `node` (once its target is free)."""
        for task in self.pending:
            if not can_take(node, task):
                continue
            if node.name in self.tries.get(task.name, []):
                continue
            return True
        return False

    def _attempt(self, task: QueueTask, node: QueueNode) -> dict[str, Any]:
        """Run `task` on `node`; an exception becomes an `error` outcome."""
        start = self.clock()
        try:
            outcome = self.run_task(task, node.name)
        except Exception as exc:  # noqa: BLE001 - run_task may raise anything; record it and move on
            outcome = {
                "passed": False,
                "status": "error",
                "output_tail": f"{type(exc).__name__}: {exc}",
                "files": [],
                "result_path": "",
            }
        outcome["seconds"] = round(self.clock() - start, 1)
        return outcome

    def _finish(self, task: QueueTask, node: QueueNode, outcome: dict[str, Any]) -> None:
        """Requeue a failed task for another node or record its final entry."""
        with self.cond:
            self.in_flight -= 1
            self.running_targets.discard(target_key(task))
            passed = bool(outcome.get("passed", False))
            status = "passed" if passed else outcome.get("status", "failed")
            if not passed and self._should_retry(task):
                self.pending.insert(0, task)
            else:
                self._record_result(task, node, outcome, status)
            self.cond.notify_all()

    def _should_retry(self, task: QueueTask) -> bool:
        """Whether another node that has not tried `task` yet may take it."""
        tried = len(self.tries.get(task.name, []))
        if tried >= self.options.max_tries:
            return False
        for node in self.nodes:
            if self._slots_for(node.name) <= 0:
                continue
            if not can_take(node, task):
                continue
            if node.name in self.tries.get(task.name, []):
                continue
            return True
        return False

    def _record_result(
        self, task: QueueTask, node: QueueNode, outcome: dict[str, Any], status: str
    ) -> None:
        """Write the final entry of `task` and save the report (resumable after every task)."""
        passed = status == "passed"
        files = list(outcome.get("files") or []) if passed else []
        self.report["tasks"][task.name] = {
            "status": status,
            "node": node.name,
            "target": task.target,
            "digest": task.digest,
            "tries": list(self.tries.get(task.name, [])),
            "files_written": files,
            "output_tail": str(outcome.get("output_tail") or "")[-TAIL_CHARS:],
            "result_path": outcome.get("result_path", ""),
            "seconds": outcome.get("seconds", 0),
            "finished_at": datetime.now().isoformat(timespec="seconds"),
        }
        save_report(self.options.report_path, self.report)

    def _summarize(self) -> dict[str, int]:
        """Count the report entries per status."""
        summary: dict[str, int] = {}
        for entry in self.report["tasks"].values():
            status = entry.get("status", "unknown")
            summary[status] = summary.get(status, 0) + 1
        return summary
