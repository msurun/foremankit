"""Tests for the local-queue runner: node dispatch, retry, refusal and the resumable report."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from foremankit.local_queue import (
    LocalQueue,
    QueueOptions,
    load_report,
)
from foremankit.local_queue_tasks import QueueTask


@dataclass
class FakeNode:
    """A node with a data ceiling."""
    name: str
    accept: str = "private"

    def accepts(self, sensitivity: str) -> bool:
        """Whether the node may see this sensitivity."""
        levels = ("normal", "internal", "private")
        return levels.index(sensitivity) <= levels.index(self.accept)


def task(name: str, target: str | None = None, **fields: Any) -> QueueTask:
    """A queue task with defaults."""
    digest = fields.pop("digest", "d1")
    return QueueTask(
        name=name,
        target=target or f"out/{name}.py",
        task="do it",
        digest=digest,
        **fields,
    )


class FakeRunner:
    """Fake provider: records calls and the peak number of parallel calls."""
    def __init__(self, results: Mapping[tuple[str, str], bool] | None = None, delay: float = 0.0) -> None:
        self.results: dict[tuple[str, str], bool] = dict(results or {})
        self.delay = delay
        self.calls: list[tuple[str, str]] = []
        self.max_parallel = 0
        self.lock = threading.Lock()
        self._active = 0

    def __call__(self, qt: QueueTask, node: str) -> dict[str, Any]:
        with self.lock:
            self.calls.append((qt.name, node))
            self._active += 1
            self.max_parallel = max(self.max_parallel, self._active)
        try:
            if self.delay:
                time.sleep(self.delay)
        finally:
            with self.lock:
                self._active -= 1
        passed = self.results.get((qt.name, node), True)
        return {
            "passed": passed,
            "output_tail": "ok" if passed else "boom",
            "files": [qt.target] if passed else [],
            "result_path": "",
        }


def test_two_nodes_run_four_tasks_in_parallel_and_save_report(tmp_path: Path) -> None:
    report_path = tmp_path / "r.json"
    opts = QueueOptions(report_path=report_path)
    runner = FakeRunner(delay=0.05)
    tasks = [task(f"t{i}") for i in range(4)]
    report = LocalQueue([FakeNode("a"), FakeNode("b")], runner, opts).run(tasks)
    assert report["summary"] == {"passed": 4}
    assert len(runner.calls) == 4
    assert runner.max_parallel == 2
    assert (tmp_path / "r.json").exists()
    on_disk = json.loads(report_path.read_text(encoding="utf-8"))
    assert on_disk["summary"] == {"passed": 4}


def test_failed_task_is_retried_on_other_node(tmp_path: Path) -> None:
    opts = QueueOptions(report_path=tmp_path / "r.json", max_tries=2)
    results = {("t1", "a"): False}
    report = LocalQueue([FakeNode("a"), FakeNode("b")], FakeRunner(results), opts).run([task("t1")])
    entry = report["tasks"]["t1"]
    assert entry["status"] == "passed"
    assert entry["tries"] == ["a", "b"]


def test_task_failing_on_every_node_is_failed(tmp_path: Path) -> None:
    opts = QueueOptions(report_path=tmp_path / "r.json", max_tries=2)
    results = {("t1", "a"): False, ("t1", "b"): False}
    report = LocalQueue([FakeNode("a"), FakeNode("b")], FakeRunner(results), opts).run([task("t1")])
    entry = report["tasks"]["t1"]
    assert entry["status"] == "failed"
    assert entry["output_tail"] == "boom"
    assert entry["files_written"] == []


def test_runtime_error_becomes_error_status(tmp_path: Path) -> None:
    opts = QueueOptions(report_path=tmp_path / "r.json")

    def boom(_task: QueueTask, _node: str) -> dict[str, Any]:
        """A provider that is down."""
        raise RuntimeError("down")

    report = LocalQueue([FakeNode("a")], boom, opts).run([task("t1")])
    entry = report["tasks"]["t1"]
    assert entry["status"] == "error"
    assert "RuntimeError" in entry["output_tail"]


def test_private_task_is_refused_when_nodes_only_accept_normal(tmp_path: Path) -> None:
    opts = QueueOptions(report_path=tmp_path / "r.json")
    runner = FakeRunner()
    report = LocalQueue([FakeNode("kaggle", accept="normal")], runner, opts).run([task("t1", sensitivity="private")])
    assert report["tasks"]["t1"]["status"] == "refused"
    assert runner.calls == []


def test_node_pin_makes_task_run_only_on_pinned_node(tmp_path: Path) -> None:
    opts = QueueOptions(report_path=tmp_path / "r.json")
    runner = FakeRunner()
    report = LocalQueue([FakeNode("a"), FakeNode("b")], runner, opts).run([task("t1", node="b")])
    assert report["tasks"]["t1"]["node"] == "b"
    assert runner.calls == [("t1", "b")]


def test_resume_skips_matching_digests_and_honours_retry_failed(tmp_path: Path) -> None:
    report_path = tmp_path / "r.json"
    nodes = [FakeNode("a")]
    # First run: t1 passes, t2 fails (t2 fails on "a")
    opts = QueueOptions(report_path=report_path)
    LocalQueue(nodes, FakeRunner({("t2", "a"): False}), opts).run([task("t1"), task("t2")])

    # Second run, same digests, retry_failed False: nothing runs
    fresh = FakeRunner()
    report = LocalQueue(nodes, fresh, opts).run([task("t1"), task("t2")])
    assert fresh.calls == []
    assert report["tasks"]["t1"]["status"] == "passed"
    assert report["tasks"]["t2"]["status"] == "failed"

    # retry_failed True: t2 runs again
    opts_retry = QueueOptions(report_path=report_path, retry_failed=True)
    fresh3 = FakeRunner()
    LocalQueue(nodes, fresh3, opts_retry).run([task("t1"), task("t2")])
    assert fresh3.calls == [("t2", "a")]

    # Change digest on t1: it runs again
    opts_same = QueueOptions(report_path=report_path, retry_failed=False)
    fresh2 = FakeRunner()
    LocalQueue(nodes, fresh2, opts_same).run([task("t1", digest="zzz"), task("t2")])
    assert ("t1", "a") in fresh2.calls


class TargetAwareRunner(FakeRunner):
    """Also records the peak parallel calls per target file."""
    def __init__(self) -> None:
        super().__init__(delay=0.05)
        self._per_target: dict[str, int] = {}
        self._per_target_max: dict[str, int] = {}

    def __call__(self, qt: QueueTask, node: str) -> dict[str, Any]:
        with self.lock:
            self._per_target[qt.target] = self._per_target.get(qt.target, 0) + 1
            self._per_target_max[qt.target] = max(self._per_target_max.get(qt.target, 0), self._per_target[qt.target])
        try:
            return super().__call__(qt, node)
        finally:
            with self.lock:
                self._per_target[qt.target] = self._per_target[qt.target] - 1


def test_tasks_with_same_target_never_run_at_once(tmp_path: Path) -> None:
    """Two tasks writing the same file are never in flight together."""
    opts = QueueOptions(report_path=tmp_path / "r.json")
    runner = TargetAwareRunner()
    tasks = [task("t1", target="shared/x.py"), task("t2", target="shared/x.py")]
    report = LocalQueue([FakeNode("a"), FakeNode("b")], runner, opts).run(tasks)
    assert report["summary"] == {"passed": 2}
    assert runner._per_target_max == {"shared/x.py": 1}


def test_zero_slots_for_a_node_forces_all_calls_to_other(tmp_path: Path) -> None:
    opts = QueueOptions(report_path=tmp_path / "r.json", slots={"a": 0})
    runner = FakeRunner()
    report = LocalQueue([FakeNode("a"), FakeNode("b")], runner, opts).run([task("t1"), task("t2")])
    assert report["summary"] == {"passed": 2}
    assert {node for _t, node in runner.calls} == {"b"}


def test_load_report_returns_empty_on_invalid_json(tmp_path: Path) -> None:
    path = tmp_path / "bad.json"
    path.write_text("{not json", encoding="utf-8")
    assert load_report(path) == {"tasks": {}}
