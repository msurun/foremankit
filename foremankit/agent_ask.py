"""`foremankit agent-ask`: ask a headless coding agent ONE read-only question about a folder.
The answer, token counts and tool calls are read from the runner's raw JSON, and content snapshots detect changes.
Normal files and the index are restored; sensitive and large files require owner recovery.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import tempfile
import time
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

from . import agent_codex, agent_quota, agent_switch
from . import agent_git as vcs
from .agent_lock import LockTimeout, git_lock
from .agent_runner import Runner, RunnerError, RunnerResult, make_runner
from .config import load_config
from .state import CallLog, StateStore

PROMPT_HEADER = ("You are answering a question about the code in the current folder. This is READ-ONLY: do not create, "
                 "edit, rename or delete any file and do not commit. You may read files and run read-only commands. "
                 "Answer in plain text.")
CHANGED = "the agent changed files: "
USAGE_KEYS = ("tokens_in", "tokens_out", "tool_calls", "thinking_tokens", "cache_read_tokens", "turns")
QUESTION_SUFFIXES = {".md", ".txt"}
SNAPSHOT_CONTENT_LIMIT_BYTES = 5_000_000  # Retain at most 5 MB per regular file.
HASH_CHUNK_BYTES = 64 * 1024  # Bound transient hashing memory to 64 KiB.
SENSITIVE_PATTERNS = (".env", ".env.*", "*.key", "*.pem", "secrets/**", ".npmrc", "*.pfx")
SENSITIVE_EXCLUSIONS = (":(exclude,glob)**/.git/**", ":(exclude,glob)**/node_modules/**")
QUOTA_TEXT_MAX_CHARS = 300      # a real quota refusal is a short message


@dataclass(frozen=True)
class AskJob:
    """One read-only question about `project`."""
    task: str
    project: Path
    runner: str
    model: str = ""
    timeout: float = 900.0
    sensitivity: str = "normal"
    name: str = "task"


@dataclass(frozen=True)
class AskBatch:
    """A folder of question files answered one after another, with one result JSON each."""
    tasks_dir: Path
    out_dir: Path
    runner: str
    project: Path
    model: str = ""
    timeout: float = 900.0
    sensitivity: str = "normal"
    state_path: Path | None = None


def parse_usage(runner_name: str, raw: str) -> dict:
    """Token counts, tool calls and turns from a runner's raw stdout; unreadable fields stay None, never raises."""
    try:
        if runner_name == "codex":
            return _codex_usage(raw or "")
        if runner_name == "opencode":
            return _opencode_usage(raw or "")
        if runner_name == "agy":
            return _agy_usage(raw or "")
    except (TypeError, ValueError, AttributeError, KeyError, OverflowError):
        pass
    return _no_usage()


def _no_usage() -> dict:
    """Every usage field unknown."""
    return dict.fromkeys(USAGE_KEYS)


def _codex_usage(raw: str) -> dict:
    """Sum completed-turn usage and count tool item IDs once; missing counters stay unknown."""
    events = agent_codex.events(raw)
    usage = _no_usage()
    if not events:
        return usage
    turns = [event for event in events if event.get("type") == "turn.completed"]
    counters = [event["usage"] for event in turns if isinstance(event.get("usage"), dict)]
    fields = {"tokens_in": "input_tokens", "tokens_out": "output_tokens",
              "cache_read_tokens": "cached_input_tokens", "thinking_tokens": "reasoning_output_tokens"}
    for field, key in fields.items():
        values = [_as_int(counter.get(key)) for counter in counters]
        usage[field] = sum(values) if values and len(values) == len(turns) and None not in values else None
    usage.update(tool_calls=agent_codex.tool_calls(events), turns=len(turns))
    return usage


def _events(raw: str) -> list[dict]:
    """The JSON objects of opencode's one-object-per-line output (other lines are ignored)."""
    events = []
    for line in raw.splitlines():
        try:
            event = json.loads(line)
        except (TypeError, ValueError):
            continue
        if isinstance(event, dict):
            events.append(event)
    return events


def _part(event: dict) -> dict:
    """The `part` object of an opencode event ({} when it is missing or not an object)."""
    part = event.get("part")
    return part if isinstance(part, dict) else {}


def _as_int(value: Any) -> int | None:
    """A JSON number or numeric string as int; None when it is missing or not a number."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        try:
            return int(float(value))
        except (TypeError, ValueError, OverflowError):
            return None


def _tokens_of(step: dict) -> dict:
    """The `tokens` object of one opencode step_finish event."""
    tokens = _part(step).get("tokens")
    return tokens if isinstance(tokens, dict) else {}


def _sum_tokens(tokens: list[dict]) -> dict:
    """Sum opencode's per-step input, output, reasoning and cache.read counters."""
    return {"tokens_in": sum(_as_int(item.get("input")) or 0 for item in tokens),
            "tokens_out": sum(_as_int(item.get("output")) or 0 for item in tokens),
            "thinking_tokens": sum(_as_int(item.get("reasoning")) or 0 for item in tokens),
            "cache_read_tokens": sum(_cache_read(item) or 0 for item in tokens)}


def _cache_read(tokens: dict) -> int | None:
    """The cache.read counter of one step, when it is there."""
    cache = tokens.get("cache")
    return _as_int(cache.get("read")) if isinstance(cache, dict) else None


def _opencode_usage(raw: str) -> dict:
    """Sum every step_finish line and count tool_use lines; without a step_finish the token fields stay None."""
    events = _events(raw)
    steps = [event for event in events if event.get("type") == "step_finish"]
    usage = _no_usage()
    usage["tool_calls"] = sum(event.get("type") == "tool_use" for event in events)
    usage["turns"] = len(steps)
    if steps:
        usage.update(_sum_tokens([_tokens_of(step) for step in steps]))
    return usage


def _agy_usage(raw: str) -> dict:
    """agy's one JSON object: usage counters (numbers may be strings) and num_turns; it reports no tool calls."""
    usage = _no_usage()
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return usage
    if not isinstance(data, dict):
        return usage
    counters = data.get("usage")
    counters = counters if isinstance(counters, dict) else {}
    usage.update(tokens_in=_as_int(counters.get("input_tokens")),
                 tokens_out=_as_int(counters.get("output_tokens")),
                 thinking_tokens=_as_int(counters.get("thinking_tokens")),
                 cache_read_tokens=_as_int(counters.get("cache_read_tokens")),
                 turns=_as_int(data.get("num_turns")))
    return usage


def build_prompt(job: AskJob) -> str:
    """The fixed read-only rules plus the question."""
    return f"{PROMPT_HEADER}\n\nQUESTION:\n{job.task}"


def _seconds(started: float) -> float:
    """Wall time since `started`, rounded to a tenth of a second."""
    return round(time.perf_counter() - started, 1)


def ask(job: AskJob, runner: Runner | None = None, raw_dir: Path | None = None) -> dict:
    """Ask ONE question read-only; returns the answer, usage, timing and the files the agent changed (and reverted)."""
    result = _ask(job, runner, raw_dir)
    CallLog().write(_event(result))
    return result


def _ask(job: AskJob, runner: Runner | None, raw_dir: Path | None) -> dict:
    """Build or take the runner, refuse early when it may not run, then do the guarded run."""
    started = time.perf_counter()
    try:
        runner = runner or make_runner(job.runner, load_config(), job.model)
    except RunnerError as error:
        return _result(job, runner, {"error": str(error), "seconds": _seconds(started)})
    refusal = _refusal(job, runner)
    if refusal:
        return _result(job, runner, {"error": refusal, "seconds": _seconds(started)})
    return _run(job, runner, raw_dir, started)


def _refusal(job: AskJob, runner: Runner) -> str:
    """Why this question may not be asked at all, or "" when it may."""
    if job.sensitivity == "private" or not runner.eligible(job.sensitivity):
        return f"{runner.name} may not receive {job.sensitivity} data"
    if runner.name in agent_switch.RUNNERS:
        switched_off = agent_switch.refusal(StateStore().load(), runner.name)
        if switched_off:
            return switched_off
    if not job.project.is_dir():
        return f"project is not an existing folder: {job.project}"
    if not job.task.strip():
        return "the question is empty"
    return ""


def _run(job: AskJob, runner: Runner, raw_dir: Path | None, started: float) -> dict:
    """Guard the run with content snapshots, including runs that raise after writing."""
    try:
        before = _status(job.project)
    except (OSError, vcs.AgentGitError) as error:
        return _result(job, runner, {"error": f"snapshot failed: {error}"})
    run = RunnerResult("")
    failure = ""
    try:
        run = runner.run(build_prompt(job), job.project, job.timeout)
    except RunnerError as error:
        failure = str(error)
    changed, rollback_error = _cleanup(job.project, before)
    failure = failure or _run_error(run, changed) or _provider_failure(runner.name, run)
    extra = {"answer": "" if failure or rollback_error else _answer(runner.name, run), "seconds": _seconds(started),
             "modified_files": changed, "raw_path": _write_raw(raw_dir, job.name, run.raw),
             "error": "; ".join(filter(None, (failure, rollback_error)))}
    return _result(job, runner, extra, parse_usage(runner.name, run.raw))


def _provider_failure(runner_name: str, run: RunnerResult) -> str:
    """Recovered provider events are harmless only when a successful run has an answer."""
    if _has_recovered_answer(runner_name, run.raw):
        return ""
    failure = provider_error(runner_name, run.raw)
    return failure or (run.reply if run.reply.startswith("FAIL") else "")



def _has_recovered_answer(runner_name: str, raw: str) -> bool:
    """Only answer events after the last failure recover a streaming provider."""
    events = _events(raw)
    errors = _provider_errors(runner_name, raw)
    if not errors:
        return bool(_raw_answer(runner_name, raw))
    if runner_name == "agy":
        return bool(_agy_response(raw))
    last_error = max(i for i, event in enumerate(events) if event in errors)
    later_events = "\n".join(json.dumps(event) for event in events[last_error + 1:])
    return bool(_raw_answer(runner_name, later_events))


def _run_error(result: RunnerResult, changed: list[str]) -> str:
    """Why the run failed after it finished: a timeout first, then the files it changed."""
    if result.timed_out:
        return "timed out"
    if result.exit_code != 0:
        return f"runner exited with code {result.exit_code}: {result.reply}"
    return f"{CHANGED}{', '.join(changed)}" if changed else ""


def _error_message(node: Any) -> str:
    """The first `message` string found anywhere in a provider error event."""
    if isinstance(node, dict):
        if isinstance(node.get("message"), str):
            return node["message"]
        return next((text for text in map(_error_message, node.values()) if text), "")
    if isinstance(node, list):
        return next((text for text in map(_error_message, node) if text), "")
    return ""


def provider_error(runner_name: str, raw: str) -> str:
    """A short error string when the runner's stream holds an error event ("" otherwise).

    opencode prints provider failures (for example HTTP 429 "Free usage limit reached")
    as `type: error` events; without this the dumped error text was returned as the
    answer and the question looked successful. Limit-like errors are tagged
    `provider_limit` so the batch can stop and the quota pause can parse a reset time.
    """
    errors = _provider_errors(runner_name, raw)
    if not errors:
        return ""
    message = _error_message(errors[-1]) or json.dumps(errors[-1])[:200]
    limited = "429" in json.dumps(errors[-1]) or agent_quota.is_quota_error(message)
    return f"{'provider_limit' if limited else 'provider_error'}: {message}"[:QUOTA_TEXT_MAX_CHARS]


def _provider_errors(runner_name: str, raw: str) -> list[dict]:
    """Normalize failed turns and agy result envelopes into provider error events."""
    events = _events(raw)
    if runner_name == "agy":
        return [event for event in events if event.get("error") or
                str(event.get("status", "")).upper() in {"FAIL", "FAILED", "FAILURE", "ERROR"}]
    return [event for event in events if event.get("type") in {"error", "turn.failed"}]


def _answer(runner_name: str, result: RunnerResult) -> str:
    """The full answer from the raw JSON; the flattened reply when the raw output carries no text."""
    return _raw_answer(runner_name, result.raw) or result.reply


def _raw_answer(runner_name: str, raw: str) -> str:
    """The full text of the runner's raw output ("" when it has none)."""
    if runner_name == "codex":
        return agent_codex.answer(agent_codex.events(raw))
    if runner_name == "agy":
        return _agy_response(raw)
    if runner_name == "opencode":
        return _opencode_text(raw)
    return _opencode_text(raw) or _agy_response(raw)


def _opencode_text(raw: str) -> str:
    """The last `text` event's full text from opencode's JSON lines."""
    texts = [str(_part(event).get("text") or "") for event in _events(raw) if event.get("type") == "text"]
    return next((text for text in reversed(texts) if text), "")


def _agy_response(raw: str) -> str:
    """agy's `response` field from its one JSON object ("" when it printed no JSON)."""
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return ""
    return str(data.get("response") or "") if isinstance(data, dict) else ""


def _write_raw(raw_dir: Path | None, name: str, raw: str) -> str:
    """Write the runner's untouched stdout to `<name>.raw.txt` and return the path ("" without a folder)."""
    if raw_dir is None:
        return ""
    try:
        raw_dir.mkdir(parents=True, exist_ok=True)
        path = raw_dir / f"{name}.raw.txt"
        path.write_text(raw or "", encoding="utf-8")
    except OSError:
        return ""
    return str(path)


@dataclass(frozen=True)
class FileSnapshot:
    """Exact file bytes or symlink target, with its original permission bits."""
    content: bytes | str | None
    mode: int
    digest: str = ""


@dataclass(frozen=True)
class ProjectSnapshot:
    """Working files and index bytes, plus per-path index entries for change detection."""
    files: dict[str, FileSnapshot]
    entries: dict[str, str]
    index_path: Path
    index_content: bytes | None
    head: str | None


def _status(project: Path) -> ProjectSnapshot | None:
    """Capture tracked and untracked files without interpreting porcelain status text."""
    try:
        vcs.git(["rev-parse", "--show-toplevel"], project)
    except vcs.AgentGitError:
        return None
    names = vcs.git(["ls-files", "-z", "--cached", "--others", "--exclude-standard"], project)
    names += _sensitive_names(project)
    files = {name: _read_file(project / name) for name in set(names.split("\0"))
             if name and ((project / name).is_file() or (project / name).is_symlink())}
    index_path = Path(vcs.git(["rev-parse", "--git-path", "index"], project).strip())
    index_path = index_path if index_path.is_absolute() else project / index_path
    entries = _index_entries(project)
    content = index_path.read_bytes() if index_path.exists() else None
    return ProjectSnapshot(files, entries, index_path, content, _head(project))


def _read_file(path: Path) -> FileSnapshot:
    """Read binary content without newline conversion, preserving symlinks as links."""
    mode = path.lstat().st_mode
    if stat.S_ISREG(mode) and (_is_sensitive(path) or
                              path.stat().st_size > SNAPSHOT_CONTENT_LIMIT_BYTES):
        return FileSnapshot(None, mode, _file_digest(path))
    if stat.S_ISLNK(mode) and _is_sensitive(path):
        return FileSnapshot(None, mode, hashlib.sha256(os.fsencode(os.readlink(path))).hexdigest())
    content = os.readlink(path) if stat.S_ISLNK(mode) else path.read_bytes()
    return FileSnapshot(content, mode)


def _is_sensitive(path: Path) -> bool:
    """Recognize sensitive names at any depth, including every secrets descendant."""
    return "secrets" in path.parts or any(
        fnmatchcase(path.name, pattern) for pattern in SENSITIVE_PATTERNS)


def _sensitive_names(project: Path) -> str:
    """List only matching ignored paths, pruning dependency and Git metadata trees."""
    # Git applies pathspecs while walking; unrelated ignored file contents are never read.
    patterns = [f":(glob)**/{pattern}" for pattern in SENSITIVE_PATTERNS]
    return vcs.git(["ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--",
                    *patterns, *SENSITIVE_EXCLUSIONS], project)


def _file_digest(path: Path) -> str:
    """Hash large files with bounded memory, retaining no original content."""
    digest = hashlib.sha256()
    with path.open("rb") as file_handle:
        while chunk := file_handle.read(HASH_CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


def _head(project: Path) -> str | None:
    """Resolve HEAD, recognizing an unborn symbolic branch explicitly."""
    try:
        return vcs.git(["rev-parse", "--verify", "HEAD"], project).strip()
    except vcs.AgentGitError:
        branch = vcs.git(["symbolic-ref", "HEAD"], project).strip()
        references = vcs.git(["for-each-ref", "--format=%(refname)", branch], project)
        if branch in references.splitlines():
            raise vcs.AgentGitError("HEAD cannot be read; repair repository metadata") from None
        return None


def _index_entries(project: Path) -> dict[str, str]:
    """Read NUL-delimited index entries so unusual path names remain intact."""
    entries = {}
    for entry in vcs.git(["ls-files", "--stage", "-z"], project).split("\0"):
        if entry:
            metadata, name = entry.split("\t", 1)
            entries[name] = entries.get(name, "") + metadata + "\n"
    return entries


def _changed_paths(before: ProjectSnapshot, after: ProjectSnapshot) -> list[str]:
    """Compare both layers: staging alone and edits with unchanged status still count."""
    paths = before.files.keys() | after.files.keys() | before.entries.keys() | after.entries.keys()
    return sorted(path for path in paths if before.files.get(path) != after.files.get(path)
                  or before.entries.get(path) != after.entries.get(path))


def _cleanup(project: Path, before: ProjectSnapshot | None) -> tuple[list[str], str]:
    """Report cleanup errors explicitly; never claim a failed restoration succeeded."""
    if before is None:
        return [], ""
    changed = []
    try:
        after = _status(project)
        if after is None:
            raise vcs.AgentGitError("repository disappeared; restore the repository metadata")
        changed = _changed_paths(before, after)
        head_changed = before.head != after.head
        _revert(project, before, changed, head_changed)
        if head_changed:
            changed.append("HEAD")
    except (OSError, vcs.AgentGitError, LockTimeout) as error:
        return changed, f"rollback failed: {error}; restore owner files from the snapshot"
    return changed, ""


def _revert(
    project: Path, before: ProjectSnapshot, changed: list[str], head_changed: bool = False,
) -> None:
    """Restore owner files, HEAD and index without checking out either owner layer."""
    failures = []
    # Children must disappear before an original file replaces their parent directory.
    for name in sorted(changed, key=lambda name: len(Path(name).parts), reverse=True):
        try:
            if _protect_from_rollback(name, changed):
                raise OSError("sensitive file left untouched; ask the owner to recover it")
            _revert_one(project / name, before.files.get(name))
        except OSError as error:
            failures.append(f"{name}: {error}")
    with git_lock(project):
        if head_changed:
            _restore_head(project, before.head)
        if changed or head_changed:
            _restore_index(before)
    if failures:
        raise OSError("; ".join(failures))


def _protect_from_rollback(name: str, changed: list[str]) -> bool:
    """Protect sensitive paths and ancestors whose removal would erase a secret."""
    path = Path(name)
    return _is_sensitive(path) or any(
        path in Path(candidate).parents and _is_sensitive(Path(candidate))
        for candidate in changed)


def _restore_head(project: Path, head: str | None) -> None:
    """Move only the ref; resetting the index would destroy staged owner changes."""
    if head is None:
        branch = vcs.git(["symbolic-ref", "HEAD"], project).strip()
        vcs.git(["update-ref", "-d", branch], project)
    else:
        vcs.git(["update-ref", "HEAD", head], project)


def _restore_index(before: ProjectSnapshot) -> None:
    """Publish saved index bytes atomically from a closed sibling temporary file."""
    if before.index_content is None:
        before.index_path.unlink(missing_ok=True)
        return
    with tempfile.NamedTemporaryFile(dir=before.index_path.parent, delete=False) as temporary:
        temporary_path = Path(temporary.name)
        try:
            temporary.write(before.index_content)
            temporary.close()
            os.replace(temporary_path, before.index_path)
        finally:
            temporary.close()
            temporary_path.unlink(missing_ok=True)


def _remove_path(path: Path) -> None:
    """Clear Windows read-only attributes before removing runner-created content."""
    if path.is_symlink():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path, onerror=vcs._make_writable_and_retry)
    elif path.exists():
        path.chmod(path.stat().st_mode | stat.S_IWRITE)
        path.unlink()


def _revert_one(path: Path, original: FileSnapshot | None) -> None:
    """Restore exact owner content and modes; never invent missing large-file bytes."""
    if original is not None and original.content is None:
        if path.is_file() and _read_file(path) == original:
            return
        raise OSError("non-restorable hash-only original; recover this file from an owner backup")
    _remove_path(path)
    if original is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    if stat.S_ISLNK(original.mode):
        path.symlink_to(original.content)
    else:
        path.write_bytes(original.content)
        path.chmod(stat.S_IMODE(original.mode))


def _result(job: AskJob, runner: Runner | None, extra: dict, usage: dict | None = None) -> dict:
    """The exact result shape of one ask (every documented key, neutral values for what did not happen)."""
    usage = usage or {}
    error = str(extra.get("error") or "")
    return {"ok": not error, "name": job.name, "runner": runner.name if runner else job.runner,
            "model": runner.model if runner else job.model, "answer": str(extra.get("answer") or ""),
            "tokens_in": usage.get("tokens_in"), "tokens_out": usage.get("tokens_out"),
            "tool_calls": usage.get("tool_calls"), "thinking_tokens": usage.get("thinking_tokens"),
            "cache_read_tokens": usage.get("cache_read_tokens"), "turns": usage.get("turns"),
            "seconds": float(extra.get("seconds") or 0.0), "modified_files": list(extra.get("modified_files") or []),
            "raw_path": str(extra.get("raw_path") or ""), "error": error}


def _event(result: dict) -> dict:
    """The `outcome` log event of one ask (kind agent_ask), so stats and the panel see it."""
    return {"event": "outcome", "id": result["name"], "provider": result["runner"], "node": None,
            "model": result["model"], "kind": "agent_ask", "cost_usd": 0.0, "verified": False,
            "verify_passed": False, "fix_rounds": 0, "reviewed": False, "blockers": 0,
            "review_fixed": False, "accepted": result["ok"], "seconds": result["seconds"]}


def ask_batch(batch: AskBatch, runner: Runner | None = None) -> list[dict]:
    """Answer every question file in name order; finished tasks are skipped so a stopped batch can be resumed."""
    runner, error = _batch_runner(batch, runner)
    results, stopped = [], error
    for path in _question_files(batch.tasks_dir):
        stored = _stored(batch.out_dir / f"{path.stem}.json")
        if stored is not None:
            results.append(stored)
            continue
        if stopped:
            results.append(_failed(batch, path.stem, stopped))
            continue
        result, stopped = _batch_task(batch, path, runner)
        results.append(result)
    return results


def _batch_runner(batch: AskBatch, runner: Runner | None) -> tuple[Runner | None, str]:
    """The injected runner, or the one named by the batch; the error when it cannot be built."""
    if runner is not None:
        return runner, ""
    try:
        return make_runner(batch.runner, load_config(), batch.model), ""
    except RunnerError as error:
        return None, str(error)


def _question_files(tasks_dir: Path) -> list[Path]:
    """Every `*.md` and `*.txt` file in `tasks_dir`, sorted by file name."""
    try:
        files = [path for path in tasks_dir.iterdir()
                 if path.is_file() and path.suffix.lower() in QUESTION_SUFFIXES]
    except OSError:
        return []
    return sorted(files, key=lambda path: path.name)


def _stored(path: Path) -> dict | None:
    """The result JSON already in `out_dir`, or None when the task still has to run."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _batch_task(batch: AskBatch, path: Path, runner: Runner | None) -> tuple[dict, str]:
    """Quota-check, ask and store one question; also returns the reason the batch must stop ("" = go on)."""
    settings = load_config()["routing"].get("agent_run", {})
    state_file = batch.state_path or agent_quota.state_path()
    quota = {"path": state_file, "settings": settings, "runner": batch.runner}
    allowed, reason = agent_quota.update_state(state_file, lambda state: _reserve(state, quota))
    if not allowed:
        return _failed(batch, path.stem, reason), reason
    result = _ask_question(batch, path, runner)
    stopped = _quota_stop(result, quota)
    _store_result(batch.out_dir, path.stem, result)
    return result, stopped


def _reserve(state: dict, quota: dict) -> tuple[bool, str]:
    """Check capacity and reserve a run in the same quota transaction."""
    now = time.time()
    allowed, reason = agent_quota.can_start(state, quota["runner"], now, quota["settings"])
    if allowed:
        agent_quota.record_run(state, quota["runner"], now)
    return allowed, reason


def _ask_question(batch: AskBatch, path: Path, runner: Runner | None) -> dict:
    """Read one question file and ask it with the batch settings, writing the raw output next to the result."""
    try:
        task = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        return _result(_job(batch, path, ""), runner, {"error": f"cannot read the question: {error}"})
    return ask(_job(batch, path, task), runner=runner, raw_dir=batch.out_dir)


def _job(batch: AskBatch, path: Path, task: str) -> AskJob:
    """The AskJob for one question file of the batch."""
    return AskJob(task=task, project=batch.project, runner=batch.runner, model=batch.model,
                  timeout=batch.timeout, sensitivity=batch.sensitivity, name=path.stem)


def _quota_stop(result: dict, quota: dict) -> str:
    """Record a quota error and return the stop reason; "" when the reply is not a quota error."""
    text = result["answer"] or result["error"]
    if len(text) > QUOTA_TEXT_MAX_CHARS or not agent_quota.is_quota_error(text):
        return ""     # a long answer about code that mentions "rate limit" or 429 is an answer, not a quota error
    hit = agent_quota.LimitHit(quota["runner"], time.time(), text)
    agent_quota.update_state(quota["path"], lambda state: agent_quota.record_quota_error(
        state, hit, quota["settings"]))
    result["ok"], result["error"] = False, result["error"] or "quota error"
    return result["error"]


def _store_result(out_dir: Path, name: str, result: dict) -> None:
    """Write the result as `<name>.json` with indent 2, creating the folder when needed."""
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / f"{name}.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    except OSError:
        pass


def _failed(batch: AskBatch, name: str, error: str) -> dict:
    """A failed result for a question that never started."""
    return _result(_job(batch, Path(name), ""), None, {"error": error})
