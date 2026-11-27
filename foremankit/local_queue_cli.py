"""`foremankit local-queue`: the command line around LocalQueue (local_queue.py).

Picks the reachable local nodes, turns each task file into a delegate call pinned to one node, and prints the report.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import local_lane
from . import verify as verify_module
from .local_queue import LocalQueue, QueueOptions, RunTask
from .local_queue_tasks import QueueTask, TaskFileError, load_tasks
from .nodes import Node

if TYPE_CHECKING:
    from .router import Router

DEFAULT_REPORT = "_local_queue_report.json"     # inside the task folder; load_tasks skips names starting with "_"


def add_parser(sub: Any) -> None:
    """Register `local-queue` on the CLI's sub-parsers."""
    parser = sub.add_parser("local-queue", help="feed a folder of task files to the free local-LLM nodes in parallel")
    parser.add_argument("--dir", required=True, help="folder of *.md task files (YAML header + task text)")
    parser.add_argument("--project", required=True, help="project folder: targets, context and verify_cwd are relative to it")
    parser.add_argument("--nodes", default="", help="comma-separated nodes (me = this machine); default: every reachable node")
    parser.add_argument("--report", default="", help=f"JSON report (default: <dir>/{DEFAULT_REPORT}); kept for --resume")
    parser.add_argument("--retry-failed", action="store_true", help="run tasks that failed in an earlier run again")
    parser.add_argument("--max-tries", type=int, default=2, help="nodes tried per task before it counts as failed")


def pick_nodes(router: Router, names: str) -> list[Node]:
    """The named nodes (refused when one is unknown), or every node of the pool that answers a probe right now."""
    pool = router.nodes()
    if names:
        return [local_lane.resolve_node(pool, name.strip()) for name in names.split(",") if name.strip()]
    return [node for node in pool if router.node_probe(node, force=True).endpoint is not None]


def router_task_runner(router: Router, project: Path) -> RunTask:
    """A RunTask that delegates the task to one node; with `verify` the router's own check decides, without it the
    answer's code block is written to the target (only that file)."""
    def run(task: QueueTask, node: str) -> dict[str, Any]:
        """Delegate `task` pinned to `node` and describe the outcome for the queue."""
        result = router.delegate(task.task, task.kind, task.sensitivity, context_files=list(task.context),
                                 verify=task.verify, verify_target=task.target if task.verify else "",
                                 verify_cwd=task.verify_cwd, node=node)
        if task.verify:
            report = result.get("verify") or {}
            passed = bool(report.get("passed"))
            return {"passed": passed, "output_tail": report.get("output_tail", ""),
                    "files": [task.target] if passed else [], "result_path": result.get("path", "")}
        return _write_unchecked(task, project, result)
    return run


def _write_unchecked(task: QueueTask, project: Path, result: dict[str, Any]) -> dict[str, Any]:
    """Write the answer's code block into the task's target (no check was asked for)."""
    answer = Path(result["path"]).read_text(encoding="utf-8")
    code = verify_module.extract_code(answer, task.target)
    outcome = {"passed": code is not None, "files": [], "result_path": result.get("path", ""),
               "output_tail": "" if code is not None else "the answer has no code block"}
    if code is not None:
        folder = verify_module.check_folder(task.verify_cwd, project)
        verify_module.FileSwap(verify_module.check_target(task.target, folder)).write(code)
        outcome["files"] = [task.target]
    return outcome


def cmd_local_queue(router: Router, args: argparse.Namespace) -> int:
    """Run the queue; print one line per task; exit 0 only when every task passed."""
    task_dir, project = Path(args.dir).resolve(), Path(args.project).resolve()
    try:
        tasks = load_tasks(task_dir)
    except TaskFileError as error:
        print(f"FAIL local-queue refused: {error}")
        return 2
    nodes = pick_nodes(router, args.nodes)
    if not nodes:
        print("FAIL local-queue: no local node is reachable")
        return 2
    report_path = Path(args.report).resolve() if args.report else task_dir / DEFAULT_REPORT
    slots = {node.name: local_lane.node_slots(router.routing, node.name) for node in nodes}
    os.chdir(project)            # the router resolves verify_cwd, targets and context files against the working folder
    options = QueueOptions(report_path, args.retry_failed, args.max_tries, slots)
    report = LocalQueue(nodes, router_task_runner(router, project), options).run(tasks)
    _print_report(report, report_path)
    return 0 if all(entry["status"] == "passed" for entry in report["tasks"].values()) else 1


def _print_report(report: dict[str, Any], report_path: Path) -> None:
    """One line per task, then where the report is."""
    for name, entry in sorted(report["tasks"].items()):
        node = entry.get("node") or "-"
        print(f"{entry['status'].upper():8} {name} -> {entry['target']} ({node}, {entry.get('seconds', 0)} s)")
    print(f"report: {report_path}")
