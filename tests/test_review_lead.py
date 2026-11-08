"""Check CLI lead identity in review results and persisted review evidence.
Fake review boundaries keep vendor processes and personal configuration out of tests.
"""
import json
from pathlib import Path

import pytest

from foremankit import agent_review, lead
from foremankit.agent_runner import OpenCodeRunner
from foremankit.vendors import lead_vendor


@pytest.fixture
def isolated_review(monkeypatch, tmp_path):
    """Replace review side effects and isolate all user and state directories."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setattr(agent_review, "read_diff", lambda *arguments: ("commit", "diff"))
    monkeypatch.setattr(agent_review, "_available", lambda *arguments: True)
    monkeypatch.setattr(agent_review, "_ask_branch", lambda *arguments: {
        "ok": True, "seconds": 0, "answer": "[]"})
    return tmp_path


@pytest.mark.parametrize("selection,model,expected", [
    ("codex", "", "openai"), ("agy", "", "google"),
    ("opencode", "host/claude-sonnet", "anthropic"),
    ("opencode", "host/gemini", "google"), ("opencode", "unmapped", "unknown"),
])
def test_cli_lead_vendor_follows_its_runner_configuration(selection, model, expected):
    """OpenCode identity follows the selected model rather than its host's name."""
    config = {"routing": {"agent_run": {selection: {"default_model": model}}}}
    assert lead_vendor(selection, config) == expected


@pytest.mark.parametrize("case", [
    ("codex", "codex", "gemini", True),
    ("codex", "agy", "gpt", False),
    ("codex", "codex", "gpt", False),
    ("agy", "agy", "deepseek", True),
    ("opencode", "codex", "gemini", True),
    ("opencode", "codex", "claude", False),
    ("opencode", "opencode", "gemini", True),
])
def test_cli_review_records_independence_from_author_and_lead(isolated_review, case):
    """Even the explicit policy override cannot label shared-vendor review independent."""
    selection, author, model, independent = case
    lead.set_lead(selection)
    entry = {"runner": author, "model": "claude", "branch": "agent-run/test"}
    config = {"routing": {"review": {"require_other_vendor": False},
                          "agent_run": {"opencode": {"default_model": "claude"}}}}
    runner = OpenCodeRunner("unused-fake-binary", model)
    result = agent_review.review(agent_review.ReviewJob(entry, isolated_review, "opencode"),
                                 {"opencode": runner}, config)
    assert (result["status"], result["independent"]) == ("ok", independent)
    event = json.loads((isolated_review / "state" / "calls.jsonl").read_text().splitlines()[-1])
    assert event["lead_vendor"] == lead_vendor(selection, config)
    assert event["independent"] is independent


@pytest.mark.parametrize("selection", ["codex", "agy", "opencode"])
def test_cli_leads_preserve_same_author_vendor_refusal(isolated_review, selection):
    """A lead selection does not bypass the default prohibition on self-review."""
    lead.set_lead(selection)
    entry = {"runner": "codex", "branch": "agent-run/test"}
    runner = OpenCodeRunner("unused-fake-binary", "gpt")
    result = agent_review.review(agent_review.ReviewJob(entry, isolated_review, "opencode"),
                                 {"opencode": runner}, {})
    assert result["status"] == "failed"
    assert result["independent"] is False
    assert "different vendor" in result["reason"]


@pytest.mark.parametrize("selection", ["claude", "external"])
def test_non_cli_leads_preserve_legacy_review_records(isolated_review, selection):
    """Legacy orchestration retains its review behavior and record fields."""
    lead.set_lead(selection)
    entry = {"runner": "codex", "branch": "agent-run/test"}
    runner = OpenCodeRunner("unused-fake-binary", "gemini")
    result = agent_review.review(agent_review.ReviewJob(entry, isolated_review),
                                 {"opencode": runner}, {})
    assert result["status"] == "ok"
    assert "lead_vendor" not in result
    assert "independent" not in result
