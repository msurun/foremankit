# Local lane

Own local-LLM nodes (config/nodes.yaml) are free and, for one-file work, more reliable than the free clouds. The local
lane sends them as much work as possible without slowing anything else down. Settings: `config/routing.yaml` `local_lane`.

## Routing
- `local_first: true` (default): for `kinds` (bulk_code, quick, summarize) at sensitivity `normal` the `llm` pool goes to the
  front of the chain. A busy or unsuited node is skipped at once; a failed check or a timeout hands the task to the rest
  of the chain (`verify.handoffs`). `internal`/`private` already start local; the sensitivity rules are unchanged.
- `delegate(node="elitedesk")` (CLI `--node`, `me` = this machine) pins a task to one node. A node that may not see the
  data refuses with a clear message; nothing falls back to a cloud.
- `race: false` (default): when on, a one-file task with a check runs on the local and the cloud lane at once and the first
  answer that passes the check wins; the checks run one after the other, so the target is never written twice at once.
  It costs one cloud call per task, hence off.

## local-queue (overnight batches)
`foremankit local-queue --dir <tasks> --project <root> [--nodes me,elitedesk] [--report r.json] [--retry-failed]`

Each `*.md` file in `<tasks>` is one task (names starting with `_` or `.` are skipped):

```markdown
---
target: foremankit/x.py              # the only file the task may write (relative to verify_cwd, else the project)
context: [foremankit/y.py]           # optional
verify: python -m pytest tests/test_x.py -q   # optional; routing.yaml verify.allowed_commands
verify_cwd: _wt/my-branch            # optional, inside the project (or verify.extra_roots)
kind: bulk_code                      # default
sensitivity: normal                  # normal | internal | private (the node must accept it)
node: ""                             # optional: only this node
---
What to write.
```

Every reachable node (or the `--nodes` list) gets its own worker threads (`local_lane.node_slots`, default 1 per node), so
the nodes work in parallel, one task each. The queue has no lock shared with agent-run or delegate. A failed task is tried
once more on another node (`--max-tries`). The JSON report is rewritten after every task (status, node, tries,
files_written, last check output) and a rerun skips the tasks that passed (or failed, without `--retry-failed`) unless
their file changed.

## agent-run-batch: `runner: local`
A plan task with `runner: local` and `target: <file>` is done by the local pool instead of opencode (whose own system
prompt fills most of a local model's 64k context): the node gets the task and the current file, its code block is written
into the agent-run worktree, the plan's check runs, and the branch is reviewed and merged with agent-merge as usual. It
runs alongside the codex/opencode tasks of the same level (`agent_run.max_parallel.local`, default 2). `model:` names a
node. `agent-review --reviewer local` gives a cheap first-pass review on own hardware.

## verify
- On Windows `bash ...` checks run with Git Bash (`FOREMANKIT_GIT_BASH`, the usual install folders, or next to `git`), never
  the WSL launcher on PATH; without Git Bash the check is refused with a clear message.
- `verify_cwd` is relative to the project folder. Put worktrees under `<project>/_wt/` so they qualify, or list absolute
  roots in `verify.extra_roots` (resolved, protected names still refused). Default: none.
