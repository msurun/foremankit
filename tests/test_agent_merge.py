"""Tests for agent_merge: verifying safe merging, conflict abortion, and branch rejection.

Validates all merge preconditions, conflict handling, post-merge recheck hooks,
and branch deletion behaviors using isolated local git repositories and lock instrumentation.
"""
from __future__ import annotations

import subprocess
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from foremankit import agent_git, agent_merge
from foremankit.agent_merge import (
    MergeOptions,
    MergeRefused,
    merge_branch,
    reject_branch,
)

IDENTITY = ["-c", "user.name=t", "-c", "user.email=t@t"]


class MergeLockProbe:
    """Assert merge Git commands run under one lock and recovery finishes before release."""

    def __init__(self) -> None:
        """Record lock ownership and the commands executed while it is held."""
        self.is_held = False
        self.acquisitions = 0
        self.commands: list[list[str]] = []
        self.run_git = agent_merge.git

    @contextmanager
    def hold(self, project: Path) -> Iterator[None]:
        """Reject nested locks and pending merges at the release boundary."""
        assert not self.is_held
        self.is_held = True
        self.acquisitions += 1
        try:
            yield
        finally:
            assert not (project / ".git" / "MERGE_HEAD").exists()
            self.is_held = False

    def execute(self, arguments: list[str], project: Path) -> str:
        """Require ownership for validation, merging, recovery and HEAD capture."""
        assert self.is_held
        self.commands.append(arguments)
        return self.run_git(arguments, project)


@pytest.fixture
def merge_lock_probe(monkeypatch: pytest.MonkeyPatch) -> MergeLockProbe:
    """Instrument lock ownership while retaining real Git operations."""
    probe = MergeLockProbe()
    monkeypatch.setattr(agent_merge, "git_lock", probe.hold)
    monkeypatch.setattr(agent_git, "git_lock", probe.hold)
    monkeypatch.setattr(agent_merge, "git", probe.execute)
    return probe


def git(repo: Path, *args: str) -> str:
    """Execute a git command within repo using test identity and return its stdout."""
    return subprocess.run(
        ["git", *IDENTITY, *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def write_files(root: Path, files: dict[str, str]) -> None:
    """Write or overwrite text files under root directory."""
    for relative_path, text in files.items():
        target = root / relative_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")


def commit_all(repo: Path, files: dict[str, str], message: str = "commit") -> None:
    """Write files into repo, stage everything, and commit with message."""
    write_files(repo, files)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Provide an initialized git repository on main with test author identity configured."""
    project_path = tmp_path / "project"
    project_path.mkdir()
    git(project_path, "init", "-q", "-b", "main")
    git(project_path, "config", "user.name", "t")
    git(project_path, "config", "user.email", "t@t")
    commit_all(project_path, {"README.md": "# test\n", "base.py": "x = 1\n"}, "initial")
    scratch = tmp_path / "lock_dir"
    scratch.mkdir()
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(scratch))
    return project_path


def prepare_merge_source(repo: Path, branch: str, files: dict[str, str]) -> dict:
    """Commit source changes and return to main with a passing merge report."""
    git(repo, "checkout", "-q", "-b", branch)
    commit_all(repo, files, "agent commit")
    git(repo, "checkout", "-q", "main")
    return {"passed": True, "branch": branch, "files": list(files)}


def test_clean_merge_creates_merge_commit_with_two_parents_and_deletes_branch(
    repo: Path, merge_lock_probe: MergeLockProbe,
) -> None:
    """A clean merge creates a 2-parent merge commit on main and removes the branch."""
    report = prepare_merge_source(repo, "agent-run/task-1", {"new_module.py": "content = 1\n"})
    report["summary"] = "add new module"
    result = merge_branch(repo, report, MergeOptions())
    parents = git(repo, "rev-list", "--parents", "-n", "1", "HEAD").strip().split()
    branch_listing = git(repo, "branch", "--list", "agent-run/task-1").strip()
    assert result["status"] == "merged"
    assert result["branch"] == "agent-run/task-1"
    assert (repo / "new_module.py").exists()
    assert len(parents) == 3
    assert branch_listing == ""
    assert result["merge_commit"] == git(repo, "rev-parse", "HEAD").strip()
    assert ["rev-parse", "HEAD"] in merge_lock_probe.commands
    assert merge_lock_probe.acquisitions == 2


def test_conflict_aborts_merge_preserves_working_tree_and_names_conflicts(
    repo: Path, merge_lock_probe: MergeLockProbe,
) -> None:
    """A merge conflict aborts, leaves working tree untouched, and names conflicting file."""
    report = prepare_merge_source(repo, "agent-run/conflict-branch", {"base.py": "x = 2\n"})
    commit_all(repo, {"base.py": "x = 3\n"}, "main change")
    pre_status = git(repo, "status", "--porcelain")
    result = merge_branch(repo, report, MergeOptions())
    assert result["status"] == "conflict"
    assert result["merge_commit"] == ""
    assert "base.py" in result["detail"]
    assert git(repo, "status", "--porcelain") == pre_status
    assert git(repo, "rev-parse", "--verify", "agent-run/conflict-branch").strip() != ""
    assert ["diff", "--name-only", "--diff-filter=U"] in merge_lock_probe.commands
    assert ["merge", "--abort"] in merge_lock_probe.commands
    assert merge_lock_probe.acquisitions == 1


def test_merge_refused_when_run_did_not_pass(repo: Path) -> None:
    """MergeRefused is raised when report passed flag is false."""
    report = {"passed": False, "branch": "agent-run/failed", "files": ["base.py"]}
    with pytest.raises(MergeRefused, match="did not pass"):
        merge_branch(repo, report, MergeOptions())


def test_merge_refused_when_review_required_without_reviewed_option(
    repo: Path,
) -> None:
    """MergeRefused is raised when review is required but options.reviewed is false."""
    report = {
        "passed": True,
        "review_required": True,
        "branch": "agent-run/needs-review",
        "files": [],
    }
    with pytest.raises(MergeRefused, match="review is required"):
        merge_branch(repo, report, MergeOptions(reviewed=False))


def test_merge_succeeds_when_review_required_and_reviewed_is_true(repo: Path) -> None:
    """Merge succeeds when review_required is true and options.reviewed is true."""
    git(repo, "checkout", "-q", "-b", "agent-run/approved")
    commit_all(repo, {"approved.py": "ok = True\n"}, "approved work")
    git(repo, "checkout", "-q", "main")
    report = {
        "passed": True,
        "review_required": True,
        "branch": "agent-run/approved",
        "files": ["approved.py"],
    }
    result = merge_branch(repo, report, MergeOptions(reviewed=True))
    assert result["status"] == "merged"
    assert (repo / "approved.py").exists()


def test_merge_refused_when_target_branch_does_not_exist(repo: Path) -> None:
    """MergeRefused is raised when the branch in the report does not exist in repo."""
    report = {"passed": True, "branch": "agent-run/missing-branch", "files": []}
    with pytest.raises(MergeRefused, match="does not exist"):
        merge_branch(repo, report, MergeOptions())


def test_merge_refused_when_current_branch_is_an_agent_run_branch(repo: Path) -> None:
    """MergeRefused is raised when project is checked out on an agent-run branch."""
    git(repo, "checkout", "-q", "-b", "agent-run/active-run")
    git(repo, "branch", "agent-run/other-run")
    report = {"passed": True, "branch": "agent-run/other-run", "files": []}
    with pytest.raises(MergeRefused, match="agent-run"):
        merge_branch(repo, report, MergeOptions())


def test_merge_refused_when_head_is_detached(repo: Path) -> None:
    """MergeRefused is raised when project HEAD is in a detached state."""
    git(repo, "branch", "agent-run/detached-source")
    git(repo, "checkout", "-q", "--detach", "main")
    report = {"passed": True, "branch": "agent-run/detached-source", "files": []}
    with pytest.raises(MergeRefused, match="detached"):
        merge_branch(repo, report, MergeOptions())


def test_merge_refused_when_target_file_has_uncommitted_changes(repo: Path) -> None:
    """MergeRefused is raised when a file modified by the branch is dirty locally."""
    git(repo, "branch", "agent-run/dirty-check")
    (repo / "base.py").write_text("x = 999\n", encoding="utf-8")
    report = {
        "passed": True,
        "branch": "agent-run/dirty-check",
        "files": ["base.py"],
    }
    with pytest.raises(MergeRefused, match="uncommitted local changes"):
        merge_branch(repo, report, MergeOptions())


def test_merge_succeeds_when_unrelated_file_has_uncommitted_changes(
    repo: Path,
) -> None:
    """Unrelated dirty files are preserved and do not prevent clean merge."""
    git(repo, "checkout", "-q", "-b", "agent-run/isolated-change")
    commit_all(repo, {"new_feature.py": "def f(): pass\n"}, "feature commit")
    git(repo, "checkout", "-q", "main")
    (repo / "unrelated_notes.txt").write_text("my notes in progress\n", encoding="utf-8")
    report = {
        "passed": True,
        "branch": "agent-run/isolated-change",
        "files": ["new_feature.py"],
    }
    result = merge_branch(repo, report, MergeOptions())
    assert result["status"] == "merged"
    assert (repo / "unrelated_notes.txt").read_text(encoding="utf-8") == "my notes in progress\n"
    assert (repo / "new_feature.py").exists()


def test_merge_refused_when_a_merge_is_already_in_progress(repo: Path) -> None:
    """MergeRefused is raised when .git/MERGE_HEAD already exists from another merge."""
    git(repo, "checkout", "-q", "-b", "conflict-side")
    commit_all(repo, {"base.py": "x = 100\n"}, "conflict commit")
    git(repo, "checkout", "-q", "main")
    git(repo, "branch", "agent-run/another")
    commit_all(repo, {"base.py": "x = 200\n"}, "main conflict commit")
    subprocess.run(
        ["git", *IDENTITY, "merge", "conflict-side"],
        check=False,
        cwd=repo,
        capture_output=True,
    )
    report = {"passed": True, "branch": "agent-run/another", "files": []}
    try:
        with pytest.raises(MergeRefused, match="merge is already in progress"):
            merge_branch(repo, report, MergeOptions())
    finally:
        git(repo, "merge", "--abort")


def test_recheck_fails_preserves_merge_and_branch_with_status_and_detail(
    repo: Path,
) -> None:
    """Failed post-merge recheck retains both the merge commit and the branch."""
    git(repo, "checkout", "-q", "-b", "agent-run/recheck-fail")
    commit_all(repo, {"feature_broken.py": "syntax error!\n"}, "broken feature")
    git(repo, "checkout", "-q", "main")
    report = {
        "passed": True,
        "branch": "agent-run/recheck-fail",
        "files": ["feature_broken.py"],
    }
    options = MergeOptions(recheck=lambda: (False, "lint error on feature_broken.py"))
    result = merge_branch(repo, report, options)
    assert result["status"] == "check_failed_after_merge"
    assert result["merge_commit"] != ""
    assert "lint error on feature_broken.py" in result["detail"]
    previous_head = git(repo, "rev-parse", "HEAD^1").strip()
    assert f"git reset --hard {previous_head}" in result["detail"]
    assert (repo / "feature_broken.py").exists()
    assert git(repo, "rev-parse", "--verify", "agent-run/recheck-fail").strip() != ""


def test_recheck_passes_completes_merge_and_deletes_branch(repo: Path) -> None:
    """Passing post-merge recheck completes merge and removes the branch."""
    git(repo, "checkout", "-q", "-b", "agent-run/recheck-pass")
    commit_all(repo, {"valid.py": "valid = True\n"}, "valid feature")
    git(repo, "checkout", "-q", "main")
    report = {
        "passed": True,
        "branch": "agent-run/recheck-pass",
        "files": ["valid.py"],
    }
    options = MergeOptions(recheck=lambda: (True, "all tests passed"))
    result = merge_branch(repo, report, options)
    branch_listing = git(repo, "branch", "--list", "agent-run/recheck-pass").strip()
    assert result["status"] == "merged"
    assert result["merge_commit"] != ""
    assert (repo / "valid.py").exists()
    assert branch_listing == ""


def test_reject_branch_deletes_specified_branch(repo: Path) -> None:
    """reject_branch deletes the agent-run branch without modifying main."""
    git(repo, "checkout", "-q", "-b", "agent-run/to-reject")
    commit_all(repo, {"junk.py": "bad code\n"}, "unwanted work")
    git(repo, "checkout", "-q", "main")
    report = {"branch": "agent-run/to-reject"}
    result = reject_branch(repo, report)
    branch_listing = git(repo, "branch", "--list", "agent-run/to-reject").strip()
    assert result["status"] == "rejected"
    assert result["branch"] == "agent-run/to-reject"
    assert branch_listing == ""


def test_reject_refused_when_branch_does_not_exist(repo: Path) -> None:
    """reject_branch raises MergeRefused when branch does not exist."""
    report = {"branch": "agent-run/ghost-branch"}
    with pytest.raises(MergeRefused, match="does not exist"):
        reject_branch(repo, report)


def test_reject_refused_when_branch_is_currently_active(repo: Path) -> None:
    """reject_branch raises MergeRefused when attempting to reject active branch."""
    git(repo, "checkout", "-q", "-b", "agent-run/active")
    report = {"branch": "agent-run/active"}
    with pytest.raises(MergeRefused, match="cannot reject active branch"):
        reject_branch(repo, report)


def test_merge_commit_message_is_truncated_to_maximum_limit(repo: Path) -> None:
    """Merge commit message is truncated to maximum allowed characters."""
    git(repo, "checkout", "-q", "-b", "agent-run/long-summary")
    commit_all(repo, {"doc.txt": "text\n"}, "doc commit")
    git(repo, "checkout", "-q", "main")
    long_summary = "X" * 300
    report = {
        "passed": True,
        "branch": "agent-run/long-summary",
        "files": ["doc.txt"],
        "summary": long_summary,
    }
    result = merge_branch(repo, report, MergeOptions())
    subject = git(repo, "log", "-1", "--format=%s").strip()
    assert result["status"] == "merged"
    assert len(subject) <= 100


def test_merge_operation_never_requires_or_invokes_push(repo: Path) -> None:
    """Merge operation works in a standalone local repo without any remote."""
    assert git(repo, "remote").strip() == ""
    git(repo, "checkout", "-q", "-b", "agent-run/no-remote")
    commit_all(repo, {"local_only.py": "value = 42\n"}, "local commit")
    git(repo, "checkout", "-q", "main")
    report = {
        "passed": True,
        "branch": "agent-run/no-remote",
        "files": ["local_only.py"],
    }
    result = merge_branch(repo, report, MergeOptions())
    assert result["status"] == "merged"
    assert git(repo, "remote").strip() == ""


def test_git_refusal_without_conflicts_is_refused_not_reported_as_conflict(repo: Path) -> None:
    """An untracked file in the way makes git refuse the merge: that is MergeRefused, not an empty 'conflict'."""
    git(repo, "checkout", "-q", "-b", "agent-run/in-the-way")
    commit_all(repo, {"new.py": "branch\n"}, "branch adds new.py")
    git(repo, "checkout", "-q", "main")
    (repo / "new.py").write_text("local untracked\n", encoding="utf-8")
    report = {"passed": True, "branch": "agent-run/in-the-way", "files": []}
    with pytest.raises(MergeRefused, match="without conflicts"):
        merge_branch(repo, report, MergeOptions())
    assert (repo / "new.py").read_text(encoding="utf-8") == "local untracked\n"
    assert git(repo, "branch", "--list", "agent-run/in-the-way").strip()


@pytest.mark.parametrize("operation", [
    reject_branch, lambda project, report: merge_branch(project, report, MergeOptions()),
])
def test_owner_branch_is_refused(repo: Path, operation: Callable[..., dict]) -> None:
    """An incorrect report must never delete an owner's ordinary branch."""
    git(repo, "branch", "release")
    report = {"passed": True, "branch": "release", "files": []}
    with pytest.raises(MergeRefused, match="start with.*agent-run/"):
        operation(repo, report)
    assert git(repo, "branch", "--list", "release").strip()


def prepare_feature(repo: Path) -> dict:
    """Create an unmerged agent commit and return its report."""
    git(repo, "checkout", "-q", "-b", "agent-run/feature")
    commit_all(repo, {"feature.py": "feature\n"})
    git(repo, "checkout", "-q", "main")
    return {"passed": True, "branch": "agent-run/feature", "files": ["feature.py"]}


def test_branch_advanced_during_recheck_is_kept(repo: Path) -> None:
    """New source commits are retained and are not part of the completed merge."""
    report = prepare_feature(repo)
    old_tip = git(repo, "rev-parse", report["branch"]).strip()

    def advance_branch() -> tuple[bool, str]:
        """Advance the source during recheck to verify cleanup preserves new work."""
        tree = git(repo, "rev-parse", f"{old_tip}^{{tree}}").strip()
        new_tip = git(repo, "commit-tree", tree, "-p", old_tip, "-m", "later").strip()
        git(repo, "update-ref", f"refs/heads/{report['branch']}", new_tip)
        return True, ""

    result = merge_branch(repo, report, MergeOptions(recheck=advance_branch))
    assert result["status"] == "merged"
    assert "branch" in result["detail"] and "kept" in result["detail"]
    assert git(repo, "rev-parse", "HEAD^2").strip() == old_tip
    assert git(repo, "rev-parse", report["branch"]).strip() != old_tip


def test_unfinished_merge_is_aborted_and_keeps_branch(repo: Path) -> None:
    """A rejected merge commit must leave no pending merge or lost source branch."""
    report = prepare_feature(repo)
    hook = repo / ".git" / "hooks" / "pre-merge-commit"
    hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    old_head = git(repo, "rev-parse", "HEAD")
    with pytest.raises(MergeRefused, match="without conflicts"):
        merge_branch(repo, report, MergeOptions())
    assert not (repo / ".git" / "MERGE_HEAD").exists()
    assert git(repo, "rev-parse", "HEAD") == old_head
    assert git(repo, "branch", "--list", report["branch"]).strip()


def test_configured_no_commit_cannot_leave_an_unfinished_merge(repo: Path) -> None:
    """Explicit commit options override repository defaults that defer committing."""
    report = prepare_feature(repo)
    git(repo, "config", "merge.options", "--no-commit")
    result = merge_branch(repo, report, MergeOptions())
    assert result["status"] == "merged"
    assert not (repo / ".git" / "MERGE_HEAD").exists()
    assert len(git(repo, "rev-list", "--parents", "-n", "1", "HEAD").split()) == 3


def test_successful_git_exit_without_merge_commit_is_refused(repo: Path) -> None:
    """Git's already-up-to-date result does not prove a two-parent merge occurred."""
    git(repo, "branch", "agent-run/empty")
    report = {"passed": True, "branch": "agent-run/empty", "files": []}
    with pytest.raises(MergeRefused, match="two parents"):
        merge_branch(repo, report, MergeOptions())
    assert not (repo / ".git" / "MERGE_HEAD").exists()
    assert git(repo, "branch", "--list", report["branch"]).strip()


def defer_merge_commit(arguments: list[str], project: Path) -> str:
    """Run real Git while simulating a configuration that defers the merge commit."""
    from foremankit.agent_git import git as run_git

    if arguments[0] == "merge" and "--no-ff" in arguments:
        arguments = [argument for argument in arguments if argument != "--commit"]
        arguments.append("--no-commit")
    return run_git(arguments, project)


def test_zero_exit_with_pending_merge_is_aborted(
    repo: Path, monkeypatch: pytest.MonkeyPatch, merge_lock_probe: MergeLockProbe,
) -> None:
    """A zero exit with MERGE_HEAD must abort before branch deletion or rechecks."""
    report = prepare_feature(repo)
    old_head = git(repo, "rev-parse", "HEAD")
    merge_lock_probe.run_git = defer_merge_commit
    with pytest.raises(MergeRefused, match="MERGE_HEAD remains"):
        merge_branch(repo, report, MergeOptions())
    assert not (repo / ".git" / "MERGE_HEAD").exists()
    assert git(repo, "rev-parse", "HEAD") == old_head
    assert git(repo, "status", "--porcelain") == ""
    assert git(repo, "branch", "--list", report["branch"]).strip()


def test_ignored_local_target_is_preserved(repo: Path) -> None:
    """Ignored files still belong to the owner and cannot be overwritten."""
    report = prepare_feature(repo)
    (repo / ".git" / "info" / "exclude").write_text("feature.py\n", encoding="utf-8")
    (repo / "feature.py").write_text("owner content\n", encoding="utf-8")
    with pytest.raises(MergeRefused, match="local changes"):
        merge_branch(repo, report, MergeOptions())
    assert (repo / "feature.py").read_text(encoding="utf-8") == "owner content\n"


def test_failed_recheck_recommends_revert_when_owner_has_edits(repo: Path) -> None:
    """Undo advice must preserve unrelated tracked edits already in the working tree."""
    report = prepare_feature(repo)
    (repo / "base.py").write_text("owner edits\n", encoding="utf-8")
    result = merge_branch(repo, report, MergeOptions(recheck=lambda: (False, "failed")))
    assert result["status"] == "check_failed_after_merge"
    assert f"git revert -m 1 {result['merge_commit']}" in result["detail"]
    assert "git reset --hard" not in result["detail"]
    assert (repo / "base.py").read_text(encoding="utf-8") == "owner edits\n"


def test_branch_verification_and_deletion_share_one_lock(
    repo: Path, merge_lock_probe: MergeLockProbe,
) -> None:
    """Cleanup holds a single non-reentrant lock from tip verification through deletion."""
    report = prepare_feature(repo)
    result = merge_branch(repo, report, MergeOptions())
    assert result["status"] == "merged"
    assert merge_lock_probe.acquisitions == 2
    assert merge_lock_probe.commands[-2:] == [
        ["rev-parse", f"refs/heads/{report['branch']}^{{commit}}"],
        ["branch", "-D", report["branch"]],
    ]


def test_failed_recheck_pins_recovery_despite_changed_original_head(repo: Path) -> None:
    """A mutable Git recovery ref cannot change the recommended recovery target."""
    report = prepare_feature(repo)
    previous_head = git(repo, "rev-parse", "HEAD").strip()

    def fail_after_changing_original_head() -> tuple[bool, str]:
        """Simulate another Git operation replacing ORIG_HEAD during validation."""
        git(repo, "update-ref", "ORIG_HEAD", report["branch"])
        return False, "failed"

    result = merge_branch(repo, report, MergeOptions(recheck=fail_after_changing_original_head))
    assert f"git reset --hard {previous_head}" in result["detail"]
    assert "ORIG_HEAD" not in result["detail"]
    assert git(repo, "rev-parse", "ORIG_HEAD").strip() != previous_head
    assert git(repo, "rev-parse", "HEAD").strip() == result["merge_commit"]


def test_failed_recheck_guards_recovery_when_head_advances(repo: Path) -> None:
    """Recovery advice protects commits created while the unlocked check runs."""
    report = prepare_feature(repo)
    previous_head = git(repo, "rev-parse", "HEAD").strip()

    def fail_after_advancing_head() -> tuple[bool, str]:
        """Create intervening owner work while the recheck is running."""
        commit_all(repo, {"later.py": "later = True\n"}, "later owner work")
        return False, "failed"

    result = merge_branch(repo, report, MergeOptions(recheck=fail_after_advancing_head))
    assert f"git reset --hard {previous_head}" in result["detail"]
    assert f"only if HEAD is still {result['merge_commit']}" in result["detail"]
    assert "working tree and index are still clean" in result["detail"]
    assert "otherwise preserve intervening commits" in result["detail"]
    assert git(repo, "rev-parse", "HEAD^1").strip() == result["merge_commit"]
