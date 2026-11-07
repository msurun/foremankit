"""Exercise independent model review with fake runners.
Only branch snapshots and the read-only guard need a real temporary git repo.
"""
import json
from pathlib import Path

import pytest

from foremankit import agent_review as review_module
from foremankit import agent_run as ar
from foremankit import agent_switch
from foremankit.agent_git import git
from foremankit.agent_review import (
    ReviewJob,
    choose_reviewer,
    parse_findings,
    resolve_entry,
    review,
)
from foremankit.agent_run import AgentRunJob, agent_run
from foremankit.agent_runner import RunnerResult
from foremankit.state import StateStore

FINDING = {"severity": "high", "file": "module.py", "line": 1,
           "problem": "wrong value", "evidence": "VALUE = 2 breaks the expected value 1"}


class FakeRunner:
    """Return canned answers and optionally violate the read-only instruction."""

    def __init__(self, name: str = "codex", answer: str = "[]", edits: bool = False):
        """Store fake behaviour without starting any vendor process."""
        self.name, self.answer, self.edits = name, answer, edits
        self.model = "deepseek"
        self.calls = []

    def eligible(self, sensitivity: str) -> bool:
        """Permit public data only."""
        return sensitivity == "normal"

    def run(self, prompt: str, cwd: Path, timeout: float) -> RunnerResult:
        """Remember prompts and optionally edit a tracked branch file."""
        self.calls.append(prompt)
        if self.edits:
            (cwd / "module.py").write_text("broken", encoding="utf-8")
        return RunnerResult(self.answer)


class RunAuthorFakeRunner:
    """Fake author runner that applies in-scope edits for agent-run."""

    def __init__(self, name: str = "agy", model: str = "gemini-pro"):
        """Initialize runner identity and call tracking."""
        self.name = name
        self.model = model
        self.prompts: list[str] = []

    def eligible(self, sensitivity: str) -> bool:
        """Allow internal data for authoring."""
        return True

    def run(self, prompt: str, cwd: Path, timeout: float) -> RunnerResult:
        """Write in-scope patch file satisfying tests."""
        self.prompts.append(prompt)
        (cwd / "module.py").write_text(
            "VALUE = 2\ndef test_ok(): assert VALUE == 2\n", encoding="utf-8"
        )
        return RunnerResult("PASS ok")


class InternalFakeRunner(FakeRunner):
    """An independent reviewer runner eligible to receive internal data."""

    def eligible(self, sensitivity: str) -> bool:
        """Permit normal and internal data sensitivity levels."""
        return sensitivity in ("normal", "internal")


@pytest.fixture
def branch_repo(tmp_path: Path) -> tuple[Path, dict]:
    """Make an agent patch commit and its author's report entry."""
    git(["init", "-q", "-b", "main"], tmp_path)
    git(["config", "user.email", "test@example.invalid"], tmp_path)
    git(["config", "user.name", "Test"], tmp_path)
    (tmp_path / "module.py").write_text("VALUE = 1\n", encoding="utf-8")
    git(["add", "."], tmp_path)
    git(["commit", "-qm", "base"], tmp_path)
    base = git(["rev-parse", "HEAD"], tmp_path).strip()
    git(["checkout", "-qb", "agent-run/test"], tmp_path)
    (tmp_path / "module.py").write_text("VALUE = 2\n", encoding="utf-8")
    git(["commit", "-qam", "patch"], tmp_path)
    return tmp_path, {"branch": "agent-run/test", "runner": "agy", "base": base, "sensitivity": "normal"}


@pytest.fixture(autouse=True)
def isolated_quota(monkeypatch, tmp_path):
    """Keep machine quota pauses out of deterministic reviewer selection."""
    monkeypatch.setattr(review_module.agent_quota, "state_path", lambda: tmp_path / "quota.json")


@pytest.mark.parametrize("author,expected", [("agy", "codex"), ("codex", "agy"),
                                           ("opencode", "codex")])
def test_auto_selects_a_different_vendor(author, expected):
    """Fixed runners and OpenCode model vendors share the same selection policy."""
    runners = {"codex": FakeRunner(), "agy": FakeRunner("agy")}
    entry = {"runner": author, "model": "deepseek", "sensitivity": "normal"}
    assert choose_reviewer(entry, "auto", {}, runners) == expected


@pytest.mark.parametrize("answer", [json.dumps([FINDING]),
                                    "```json\n" + json.dumps([FINDING]) + "\n```",
                                    "Found this: " + json.dumps([FINDING]) + " end"])
def test_json_is_parsed_inside_surrounding_text(answer):
    """Formatting wrappers do not discard valid findings."""
    assert parse_findings(answer) == [FINDING]


@pytest.mark.parametrize("answer,status", [("garbage", "unparsable"), ("[]", "ok")])
def test_answer_status_and_raw_text_are_preserved(branch_repo, answer, status):
    """An empty list succeeds while unreadable output keeps its evidence."""
    project, entry = branch_repo
    result = review(ReviewJob(entry, project), {"codex": FakeRunner(answer=answer)}, {})
    assert (result["status"], result["raw_text"], result["counts_by_severity"]["high"]) == (
        status, answer, 0)


def test_only_the_author_vendor_available_is_skipped(branch_repo):
    """Auto cannot silently fall back to a same-vendor review."""
    project, entry = branch_repo
    result = review(ReviewJob(entry, project), {"agy": FakeRunner("agy")}, {})
    assert (result["status"], result["reason"]) == (
        "skipped", "no reviewer of a different vendor than google is available")


def test_explicit_same_vendor_is_refused(branch_repo):
    """An explicit name still requires vendor independence by default."""
    project, entry = branch_repo
    result = review(ReviewJob(entry, project, "agy"), {"agy": FakeRunner("agy")}, {})
    assert result["status"] == "failed" and "different vendor" in result["reason"]


def test_owner_branches_are_refused(branch_repo):
    """Only agent-run branches may be submitted for model review."""
    project, entry = branch_repo
    entry["branch"] = "main"
    result = review(ReviewJob(entry, project), {}, {})
    assert result["status"] == "failed" and "agent-run/" in result["reason"]


def test_oversized_diff_is_refused_before_running(branch_repo):
    """The character cap avoids sending an incomplete patch."""
    project, entry = branch_repo
    config = {"routing": {"agent_run": {"review": {"max_diff_chars": 1}}}}
    result = review(ReviewJob(entry, project), {"codex": FakeRunner()}, config)
    assert result["status"] == "failed" and "split the review" in result["reason"]


def test_disabled_codex_is_skipped():
    """Runner switches apply before automatic selection."""
    agent_switch.set_switch(StateStore(), "codex", "off")
    runners = {"codex": FakeRunner(), "opencode": FakeRunner("opencode")}
    assert choose_reviewer({"runner": "agy", "sensitivity": "normal"}, "auto", {}, runners) == "opencode"


def test_paused_codex_is_skipped(monkeypatch):
    """A quota pause sends review to the next independent runner."""
    monkeypatch.setattr(review_module.agent_quota, "load_state",
                        lambda path: {"codex": {"paused_until": 1e20}})
    runners = {"codex": FakeRunner(), "opencode": FakeRunner("opencode")}
    assert choose_reviewer({"runner": "agy", "sensitivity": "normal"}, "auto", {}, runners) == "opencode"


def test_reviewer_edits_are_reverted_by_ask(branch_repo, monkeypatch):
    """Inspect guard results before the temporary branch worktree is removed."""
    project, entry = branch_repo
    original_ask = review_module.agent_ask.ask
    observed = []

    def observe_guard(job, runner):
        """Observe restored contents before review removes its detached worktree."""
        answer = original_ask(job, runner)
        observed.append((job.project / "module.py").read_text(encoding="utf-8"))
        return answer

    monkeypatch.setattr(review_module.agent_ask, "ask", observe_guard)
    result = review(ReviewJob(entry, project), {"codex": FakeRunner(edits=True)}, {})
    assert result["status"] == "failed" and observed == ["VALUE = 2\n"]


def test_model_review_event_is_separate_from_owner_verdict(branch_repo, tmp_path):
    """The model log never records an owner accept or reject decision."""
    project, entry = branch_repo
    review(ReviewJob(entry, project), {"codex": FakeRunner()}, {})
    rows = (tmp_path / "state" / "calls.jsonl").read_text(encoding="utf-8").splitlines()
    event = json.loads(rows[-1])
    assert (event["event"], event["branch"], event["reviewer"]) == (
        "agent_run_model_review", entry["branch"], "codex")



def test_report_entry_resolves_by_task_id(branch_repo):
    """A batch report can identify a branch without a separate branch argument."""
    project, entry = branch_repo
    report_path = project / "report.json"
    report_path.write_text(json.dumps({"tasks": [{"id": "test", **entry}]}), encoding="utf-8")
    result = review(ReviewJob(f"{report_path}#test", project), {"codex": FakeRunner()}, {})
    assert result["status"] == "ok" and result["branch"] == entry["branch"]


def test_internal_data_excludes_ineligible_reviewers():
    """Vendor independence cannot override a runner's data ceiling."""
    assert choose_reviewer({"runner": "agy", "sensitivity": "internal"}, "auto", {},
                           {"codex": FakeRunner()}) is None


def test_explicit_same_vendor_can_be_allowed_by_policy():
    """The legacy policy exception applies only to explicit reviewer requests."""
    config = {"routing": {"review": {"require_other_vendor": False}}}
    assert choose_reviewer({"runner": "agy", "sensitivity": "normal"}, "agy", config,
                           {"agy": FakeRunner("agy")}) == "agy"


def test_findings_are_sorted_high_first():
    """A lower severity finding cannot hide an urgent defect in text output."""
    answer = json.dumps([{**FINDING, "severity": "low"}, FINDING])
    assert parse_findings(answer) == [FINDING, {**FINDING, "severity": "low"}]


def _init_repo(repo: Path) -> None:
    """Initialize a git repository with an initial passing test file."""
    repo.mkdir()
    git(["init", "-q", "-b", "main"], repo)
    git(["config", "user.email", "test@example.invalid"], repo)
    git(["config", "user.name", "Test"], repo)
    (repo / "module.py").write_text("VALUE = 1\ndef test_ok(): assert VALUE == 1\n", encoding="utf-8")
    git(["add", "."], repo)
    git(["commit", "-qm", "init"], repo)


def _run_internal_job(repo: Path) -> dict:
    """Run an internal agent-run job and return the execution report."""
    author = RunAuthorFakeRunner(name="agy", model="gemini-pro")
    job = AgentRunJob(
        task="Update VALUE to 2",
        project=repo,
        scope=("module.py",),
        check="python -m pytest -q",
        runner="agy",
        sensitivity="internal",
    )
    return agent_run(job, runner=author)


@pytest.fixture
def internal_run_project(tmp_path: Path, monkeypatch) -> tuple[Path, Path, dict]:
    """Produce an internal run report through agent_run and save it to disk."""
    scratch = tmp_path / "tmpdir"
    scratch.mkdir()
    monkeypatch.setattr(ar.tempfile, "gettempdir", lambda: str(scratch))

    repo = tmp_path / "proj"
    _init_repo(repo)
    report = _run_internal_job(repo)
    report_path = repo / "report.json"
    report_path.write_text(json.dumps(report), encoding="utf-8")
    return repo, report_path, report


def test_standalone_report_resolution_preserves_sensitivity(internal_run_project):
    """Resolving a standalone run report preserves its exact sensitivity field."""
    repo, report_path, _report = internal_run_project
    entry = resolve_entry(ReviewJob(str(report_path), repo))
    assert entry["sensitivity"] == "internal"


def test_automatic_reviewer_selection_excludes_opencode_for_internal_run(internal_run_project):
    """Automatic reviewer selection must never dispatch an internal diff to opencode."""
    repo, report_path, _report = internal_run_project
    opencode_runner = FakeRunner("opencode")
    runners = {"opencode": opencode_runner}
    job = ReviewJob(str(report_path), repo, reviewer="auto")
    result = review(job, runners=runners, config={})
    assert result["status"] == "skipped"
    assert opencode_runner.calls == []


def test_explicit_opencode_selection_refuses_internal_run(internal_run_project):
    """Explicit opencode review request must be skipped rather than leaking internal diff."""
    repo, report_path, _report = internal_run_project
    opencode_runner = FakeRunner("opencode")
    runners = {"opencode": opencode_runner}
    job = ReviewJob(str(report_path), repo, reviewer="opencode")
    result = review(job, runners=runners, config={})
    assert result["status"] == "skipped"
    assert opencode_runner.calls == []


def test_eligible_independent_reviewer_receives_internal_sensitivity(
    internal_run_project, monkeypatch
):
    """An eligible reviewer of a different vendor receives AskJob with internal sensitivity."""
    repo, report_path, _report = internal_run_project
    codex_runner = InternalFakeRunner("codex")
    runners = {"codex": codex_runner, "opencode": FakeRunner("opencode")}
    captured_jobs = []
    original_ask = review_module.agent_ask.ask

    def capture_ask(job, runner):
        """Intercept ask call to verify AskJob sensitivity without real model invocation."""
        captured_jobs.append(job)
        return original_ask(job, runner=runner)

    monkeypatch.setattr(review_module.agent_ask, "ask", capture_ask)
    job = ReviewJob(str(report_path), repo, reviewer="auto")
    result = review(job, runners=runners, config={})
    assert result["status"] == "ok"
    assert len(captured_jobs) == 1
    assert captured_jobs[0].sensitivity == "internal"



@pytest.mark.parametrize("requested", ["auto", "codex"])
def test_legacy_reports_refuse_normal_only_reviewers(requested):
    """An absent label must not authorize disclosure of an internal diff."""
    assert choose_reviewer({"runner": "agy"}, requested, {}, {"codex": FakeRunner()}) is None


@pytest.mark.parametrize("is_batch", [False, True])
def test_reports_resolve_by_run_identifier(tmp_path, is_batch):
    """Both report shapes expose the standalone execution identifier."""
    entry = {"id": "task", "run_id": "execution", "branch": "agent-run/test"}
    report = {"tasks": [entry]} if is_batch else entry
    report_path = tmp_path / "report.json"
    report_path.write_text(json.dumps(report), encoding="utf-8")
    assert resolve_entry(ReviewJob(f"{report_path}#execution", tmp_path)) == entry


@pytest.mark.parametrize("entries", [
    [{"id": "shared"}, {"run_id": "shared"}],
    [{"run_id": "shared"}, {"run_id": "shared"}],
    [{"id": "other"}],
])
def test_report_selectors_require_exactly_one_match(tmp_path, entries):
    """Cross-field collisions and absent identifiers cannot choose an arbitrary task."""
    report_path = tmp_path / "report.json"
    report_path.write_text(json.dumps({"tasks": entries}), encoding="utf-8")
    with pytest.raises(ValueError, match="exactly one"):
        resolve_entry(ReviewJob(f"{report_path}#shared", tmp_path))


@pytest.mark.parametrize("label,expected", [({}, "internal"),
    ({"sensitivity": "normal"}, "normal"), ({"sensitivity": "internal"}, "internal")])
def test_ask_uses_effective_report_sensitivity(branch_repo, monkeypatch, label, expected):
    """Ask receives the same effective label used to authorize its reviewer."""
    project, entry = branch_repo
    entry.pop("sensitivity")
    captured = []

    def capture_question(job, runner):
        """Capture the boundary label without invoking a model."""
        captured.append(job.sensitivity)
        return {}

    monkeypatch.setattr(review_module.agent_ask, "ask", capture_question)
    snapshot = review_module.read_diff(project, entry, {})
    review_module._ask_branch(ReviewJob(entry, project), snapshot, {**entry, **label},
                              InternalFakeRunner())
    assert captured == [expected]


@pytest.mark.parametrize("requested", ["auto", "codex"])
def test_private_reports_refuse_even_internal_reviewers(requested):
    """Private data cannot be disclosed through either reviewer selection path."""
    assert choose_reviewer({"runner": "agy", "sensitivity": "private"}, requested, {},
                           {"codex": InternalFakeRunner()}) is None


def test_branch_lookup_still_selects_the_matching_report_entry(tmp_path):
    """Branch selection remains available when reports contain multiple executions."""
    entry = {"run_id": "execution", "branch": "agent-run/test"}
    report_path = tmp_path / "report.json"
    report_path.write_text(json.dumps({"tasks": [entry, {"branch": "agent-run/other"}]}),
                           encoding="utf-8")
    assert resolve_entry(ReviewJob("agent-run/test", tmp_path, report=report_path)) == entry


def test_matching_both_identifier_fields_counts_one_entry(tmp_path):
    """One entry matching both fields is not an ambiguous selector."""
    entry = {"id": "shared", "run_id": "shared"}
    report_path = tmp_path / "report.json"
    report_path.write_text(json.dumps({"tasks": [entry]}), encoding="utf-8")
    assert resolve_entry(ReviewJob(f"{report_path}#shared", tmp_path)) == entry
