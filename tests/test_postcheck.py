"""Check verification handoffs, rollback preservation, and effective sensitivity in reviews.

Candidate repairs synchronize in result context, and private tasks never leak to cloud reviewers.
"""
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from foremankit import review
from foremankit.postcheck import ReviewStage, VerifyRun, verify_with_handoffs
from foremankit.records import CallContext, RouterError, TaskRequest, VerifySpec


def _review_result() -> dict:
    """Build an already verified answer with distinguishable publication metadata."""
    return {"id": "review", "_text": "```python\nprint('good')\n```",
            "path": "good.md", "preview": "good", "truncated": False,
            "_ctx": CallContext("review", "quick", "normal", False, 10, 100, []),
            "_cand": Mock(key="author"), "verify": {"passed": True},
            "tokens_in": 10, "tokens_out": 20, "cost_usd": 0.25, "latency_s": 1.0}


def _repair_payload(label: str) -> dict:
    """Build a paid repair response with its own answer metadata."""
    return {"_text": f"```python\nprint('{label}')\n```", "path": f"{label}.md",
            "preview": label, "truncated": False, "tokens_in": 2, "tokens_out": 3,
            "cost_usd": 0.125, "latency_s": 0.5}


def _run_review(router: Mock, result: dict, spec: VerifySpec | None) -> None:
    """Exercise the caller that publishes the review fixed flag."""
    finding = review.Finding("blocker", "target.py", "repair", "good", "change", True)
    stage = ReviewStage(router)
    with patch.object(stage, "review_code", return_value={"findings": [finding]}):
        stage.run(result, TaskRequest("repair", "quick"), spec)


@pytest.fixture
def review_repair(tmp_path: Path) -> tuple:
    """Prepare disk and answer state before a review repair and one verification retry."""
    target = tmp_path / "target.py"
    target.write_text("print('good')\n", encoding="utf-8")
    spec = VerifySpec("check", "target.py", ["check"], target, tmp_path)
    router = Mock(routing={"verify": {"max_rounds": 1, "conventions": False}})
    router.caller.call.side_effect = [_repair_payload("candidate"), _repair_payload("final")]
    return router, _review_result(), spec


def test_failed_review_repair_keeps_previous_answer_and_measured_failure(review_repair):
    """Rejected repairs retain answer metadata and disk while reporting diagnostics and costs."""
    router, result, spec = review_repair
    previous = result.copy()
    with patch("foremankit.verify.run_command", return_value=(False, "repair failed")):
        _run_review(router, result, spec)
    assert result["review"]["fixed"] is False
    assert (result["_text"], result["path"], result["preview"], result["_ctx"], result["truncated"]) == (
        previous["_text"], previous["path"], previous["preview"], previous["_ctx"], previous["truncated"])
    assert spec.path.read_text(encoding="utf-8") == "print('good')\n"
    assert result["verify"] == {"command": "check", "target": "target.py", "fix_rounds": 1,
                                "passed": False, "output_tail": "repair failed"}
    assert result["verify_before_review"] == previous["verify"]
    assert (result["tokens_in"], result["tokens_out"], result["cost_usd"], result["latency_s"]) == (
        14, 26, 0.5, 2.0)


def test_successful_review_verification_publishes_final_retry(review_repair):
    """Verification retries publish the last passing repair and its context."""
    router, result, spec = review_repair
    with patch("foremankit.verify.run_command", side_effect=[(False, "retry"), (True, "ok")]):
        _run_review(router, result, spec)
    assert result["review"]["fixed"] is True
    assert (result["_text"], result["path"], result["preview"]) == (
        _repair_payload("final")["_text"], "final.md", "final")
    assert result["_ctx"].call_id == "review-fix1"
    assert result["verify"]["passed"] is True
    assert spec.path.read_text(encoding="utf-8") == "print('final')\n"


def test_review_repair_without_spec_publishes_candidate(review_repair):
    """A repair without a verification specification retains immediate publication."""
    router, result, spec = review_repair
    _run_review(router, result, None)
    assert result["review"]["fixed"] is True
    assert (result["_text"], result["path"], result["preview"]) == (
        _repair_payload("candidate")["_text"], "candidate.md", "candidate")
    assert result["_ctx"].call_id == "review-review-fix"
    assert result["verify"] == {"passed": True}
    assert spec.path.read_text(encoding="utf-8") == "print('good')\n"


def test_handoffs_exclude_only_the_failed_source():
    """Retrying work may use another provider from the same company."""
    router = Mock(routing={"verify": {"handoffs": 1}})
    router.run_chain.side_effect = RouterError("no source")
    candidate = Mock(key="agy")
    result = {"_cand": candidate, "verify": {}}
    verification = Mock(report={"passed": False}, failure="check failed")
    with patch("foremankit.postcheck.VerifyRun", return_value=verification):
        verify_with_handoffs(router, result, TaskRequest("write code", "quick"), Mock())
    assert router.run_chain.call_args.kwargs["exclude"] == ("agy",)


def test_failed_verification_of_new_target_rolls_back_and_reviews_candidate_code(tmp_path: Path):
    """A new target deleted by rollback is still reviewed from candidate text without error."""
    # In plain words:
    # When verification fails for a newly created target, FileSwap restores disk state
    # by deleting the file. ReviewStage must inspect the candidate answer directly instead
    # of reading the unlinked file, avoiding FileNotFoundError while preserving rollback.
    target_path = tmp_path / "new_target.py"
    target_path.unlink(missing_ok=True)
    candidate_code = "print('new candidate logic')\n"
    result = {"id": "t1", "_text": f"```python\n{candidate_code}```",
              "_ctx": CallContext("t1", "quick", "normal", False, 10, 100, [])}
    spec = VerifySpec("check", "new_target.py", ["check"], target_path, tmp_path)
    router = Mock(routing={"verify": {"max_rounds": 0}})

    with patch("foremankit.verify.run_command", return_value=(False, "syntax error")):
        VerifyRun(router, result, spec).execute()
        job = ReviewStage._job(result, TaskRequest("build feature", "quick"), spec)

    assert not target_path.exists()
    assert job.code == candidate_code
    assert "syntax error" in job.check_summary


def test_failed_verification_of_existing_target_restores_file_and_reviews_candidate_code(tmp_path: Path):
    """An existing target restored after failed verification still gives candidate code to review."""
    # In plain words:
    # When verification fails on an existing file, rollback restores the original code on disk.
    # ReviewStage must review the candidate's proposed failing code rather than reading back
    # the restored original code from the filesystem.
    target_path = tmp_path / "existing_target.py"
    target_path.write_text("print('original version')\n", encoding="utf-8")
    candidate_code = "print('candidate buggy version')\n"
    result = {"id": "t2", "_text": f"```python\n{candidate_code}```",
              "_ctx": CallContext("t2", "quick", "normal", False, 10, 100, [])}
    spec = VerifySpec("check", "existing_target.py", ["check"], target_path, tmp_path)
    router = Mock(routing={"verify": {"max_rounds": 0}})

    with patch("foremankit.verify.run_command", return_value=(False, "assertion failed")):
        VerifyRun(router, result, spec).execute()
        job = ReviewStage._job(result, TaskRequest("fix bug", "quick"), spec)

    assert target_path.read_text(encoding="utf-8") == "print('original version')\n"
    assert job.code == candidate_code
    assert "assertion failed" in job.check_summary


def test_verification_repair_synchronizes_result_and_feeds_repaired_code_to_review(tmp_path: Path):
    """A repaired verification candidate updates the result and feeds into review."""
    # In plain words:
    # When verification fails, author fix iterations update candidate code and CallContext.
    # Synchronization ensures ReviewStage receives the repaired code and context rather
    # than the initial broken attempt.
    target_path = tmp_path / "repaired.py"
    repaired_code = "print('repaired candidate logic')\n"
    repaired_text = f"```python\n{repaired_code}```"
    fixed_payload = {"_text": repaired_text, "path": "fixed.md", "preview": "fixed",
                     "truncated": False, "tokens_in": 10, "tokens_out": 20, "cost_usd": 0.001, "latency_s": 0.5}
    result = {"id": "t3", "path": "init.md", "preview": "init", "truncated": False,
              "tokens_in": 10, "tokens_out": 20, "cost_usd": 0.001, "latency_s": 0.5,
              "_text": "```python\nprint('broken')\n```", "_cand": Mock(key="author"),
              "_ctx": CallContext("t3", "quick", "normal", False, 10, 100, [])}
    spec = VerifySpec("check", "repaired.py", ["check"], target_path, tmp_path)
    router = Mock(routing={"verify": {"max_rounds": 1, "conventions": False}})
    router.caller.call.return_value = fixed_payload

    with patch("foremankit.verify.run_command", side_effect=[(False, "broken"), (True, "ok")]):
        VerifyRun(router, result, spec).execute()
        job = ReviewStage._job(result, TaskRequest("fix feature", "quick"), spec)

    assert result["_text"] == repaired_text
    assert result["_ctx"].call_id == "t3-fix1"
    assert job.code == repaired_code


def test_private_kind_request_with_default_sensitivity_never_dispatches_review_to_cloud(
        monkeypatch, make_router, mock):
    """A private-kind task with default sensitivity keeps review private and off cloud."""
    # In plain words:
    # Tasks with kind='private' default to request sensitivity='normal'. prepare_context
    # establishes an effective sensitivity of 'private'. ReviewStage derives this effective
    # sensitivity to prevent private code from being dispatched to cloud reviewer models.
    monkeypatch.setenv("GEMINI_API_KEY", "secret-key")
    router = make_router()
    result = {"id": "priv-1", "_text": "```python\nSECRET_KEY = 'secret'\n```",
              "_cand": Mock(key="local_llm"),
              "_ctx": CallContext("priv-1", "private", "private", False, 10, 100, [])}
    request = TaskRequest("write auth", "private", "normal")

    router.reviewer.run(result, request, spec=None)

    assert result["review"]["skipped"]
    assert "generativelanguage.googleapis.com" not in " ".join(mock.calls)
