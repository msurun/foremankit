"""`runner: local` in agent-run plans and batches, `--reviewer local`, and the local-queue command line adapter.

No model and no git: the batch runs with an injected run_one, the queue adapter with a fake router.
"""
import threading
import time

import pytest

from foremankit import agent_review, local_queue_cli
from foremankit.agent_batch import BatchContext, run_batch
from foremankit.agent_plan import PlanError, parse_plan
from foremankit.local_queue_tasks import QueueTask

RAW = {"id": "t1", "task_file": "t1.md", "scope": ["pkg/**"], "check": "python -m pytest -q"}


def test_plan_accepts_runner_local_with_a_target():
    """A local task names the one file it writes."""
    [task] = parse_plan({"tasks": [{**RAW, "runner": "local", "target": "pkg/mod.py"}]})
    assert (task.runner, task.target) == ("local", "pkg/mod.py")


@pytest.mark.parametrize("target", ["", "/abs/x.py", "../x.py"])
def test_plan_refuses_runner_local_without_a_safe_target(target):
    """No target, an absolute one or one leaving the repository is refused."""
    with pytest.raises(PlanError):
        parse_plan({"tasks": [{**RAW, "runner": "local", "target": target}]})


class SlowRunOne:
    """Fake run_one: records the jobs and the peak number of runs at the same time."""

    def __init__(self):
        """Set up the counters."""
        self.jobs, self.running, self.peak, self.lock = [], 0, 0, threading.Lock()

    def __call__(self, job):
        """Pretend to run the job for a moment."""
        with self.lock:
            self.jobs.append(job)
            self.running += 1
            self.peak = max(self.peak, self.running)
        time.sleep(0.1)
        with self.lock:
            self.running -= 1
        return {"passed": True, "branch": f"b-{job.runner}", "files": [job.target or "x"]}


def test_batch_runs_local_and_codex_tasks_side_by_side(tmp_path):
    """A local task and a codex task of the same level run at once; the local job carries its target."""
    for name in ("a", "b"):
        (tmp_path / f"{name}.md").write_text("do it", encoding="utf-8")
    plan = parse_plan({"tasks": [{**RAW, "id": "a", "task_file": "a.md", "scope": ["a/**"], "runner": "local",
                                  "target": "a/x.py"},
                                 {**RAW, "id": "b", "task_file": "b.md", "scope": ["b/**"], "runner": "codex"}]})
    run_one = SlowRunOne()
    context = BatchContext(tmp_path, tmp_path, run_one, {"max_parallel": {"local": 1, "codex": 1}},
                           tmp_path / "quota.json")
    report = run_batch(plan, context)
    assert [entry["status"] for entry in report["tasks"]] == ["passed", "passed"]
    assert run_one.peak == 2
    assert {job.runner: job.target for job in run_one.jobs} == {"local": "a/x.py", "codex": ""}


def test_local_reviewer_is_offered(monkeypatch):
    """agent-review can pick the local pool as an explicit reviewer."""
    monkeypatch.setattr(agent_review, "make_runner", lambda name, config: (_ for _ in ()).throw(
        agent_review.RunnerError("not configured")))
    monkeypatch.setattr(agent_review, "_local_reviewer", lambda config: "LOCAL")
    assert agent_review._runners({}, None) == {"local": "LOCAL"}


class FakeRouter:
    """Records delegate calls and answers with a canned result."""

    def __init__(self, result):
        """Keep the canned result."""
        self.result, self.calls = result, []

    def delegate(self, task, kind, sensitivity, **options):
        """Record the call."""
        self.calls.append((task, kind, sensitivity, options))
        return self.result


def test_queue_adapter_pins_the_node_and_reads_the_check(tmp_path):
    """With a check the router's verify report decides; the call is pinned to the worker's node."""
    router = FakeRouter({"verify": {"passed": True, "output_tail": "ok"}, "path": "p.md"})
    task = QueueTask("t", "pkg/x.py", "do", verify="python -m pytest -q", verify_cwd="repo")
    outcome = local_queue_cli.router_task_runner(router, tmp_path)(task, "elitedesk")
    assert outcome == {"passed": True, "output_tail": "ok", "files": ["pkg/x.py"], "result_path": "p.md"}
    options = router.calls[0][3]
    assert (options["node"], options["verify_target"], options["verify_cwd"]) == ("elitedesk", "pkg/x.py", "repo")


def test_queue_adapter_without_check_writes_only_the_target(tmp_path):
    """No check: the answer's code block lands in the target, nothing else is written."""
    answer = tmp_path / "answer.md"
    answer.write_text("pkg/x.py\n```python\nx = 1\n```\n", encoding="utf-8")
    task = QueueTask("t", "pkg/x.py", "do")
    outcome = local_queue_cli.router_task_runner(FakeRouter({"path": str(answer)}), tmp_path)(task, "me")
    assert outcome["passed"] and outcome["files"] == ["pkg/x.py"]
    assert (tmp_path / "pkg" / "x.py").read_text(encoding="utf-8") == "x = 1\n"


def test_queue_adapter_refuses_a_target_outside_the_project(tmp_path):
    """A target that escapes the project is refused by the same checks as delegate's verify_target."""
    answer = tmp_path / "answer.md"
    answer.write_text("```python\nx = 1\n```\n", encoding="utf-8")
    task = QueueTask("t", "../evil.py", "do")
    with pytest.raises(ValueError, match="outside"):
        local_queue_cli.router_task_runner(FakeRouter({"path": str(answer)}), tmp_path / "p")(task, "me")
    assert not (tmp_path / "evil.py").exists()
