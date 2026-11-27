"""Tests for the race() helper: one task on the local and cloud lanes at once, first passing answer wins."""
from __future__ import annotations

import time

import pytest

from foremankit import netguard
from foremankit.race import race
from foremankit.records import RouterError, TaskRequest

# Shared across tests so the order in which lanes are verified can be asserted.
VERIFIED: list[str] = []


class FakeRouter:
    """Stands in for Router: per-lane canned answer, optional delay, and a record of which lanes ran."""

    def __init__(self, answers: dict[str, object], delays: dict[str, float] | None = None):
        self._answers = answers
        self._delays = delays or {}
        self.lanes_called: list[str] = []

    def run_chain(self, request) -> dict[str, str]:
        """Record the lane, sleep its delay, then return its canned answer or raise the canned error."""
        self.lanes_called.append(request.lane)
        time.sleep(self._delays.get(request.lane, 0))
        answer = self._answers[request.lane]
        if isinstance(answer, BaseException):
            raise answer
        return {"lane": request.lane, "outcome": answer}


class FakeVerifyRun:
    """Stands in for VerifyRun: marks the result passed/failed by its canned outcome and logs the lane."""

    def __init__(self, router, result, spec):
        self.result = result

    def execute(self) -> None:
        """Stamp the result with its pass/fail verdict and append its lane to the shared VERIFIED log."""
        self.result["verify"] = {"passed": self.result["outcome"] == "pass"}
        VERIFIED.append(self.result["lane"])


@pytest.fixture(autouse=True)
def clear_verified():
    """Reset the shared verification log before and after every test."""
    VERIFIED.clear()
    yield
    VERIFIED.clear()


def make_request() -> TaskRequest:
    """A fresh task request; spec is None because the fakes ignore it."""
    return TaskRequest("t", "bulk_code")


def test_local_passes_first_wins_without_waiting_for_cloud():
    """A passing local answer (no delay) is returned before the slow cloud answer starts."""
    router = FakeRouter({"local": "pass", "cloud": "pass"}, delays={"cloud": 0.3})
    started = time.monotonic()
    result = race(router, make_request(), None, verify_run=FakeVerifyRun)
    elapsed = time.monotonic() - started
    assert result["race"]["lane"] == "local"
    assert elapsed < 0.25


def test_local_fails_first_then_cloud_passes_returns_cloud():
    """A failing local answer is checked, then the passing cloud answer wins."""
    router = FakeRouter({"local": "fail", "cloud": "pass"}, delays={"cloud": 0.1})
    result = race(router, make_request(), None, verify_run=FakeVerifyRun)
    assert result["lane"] == "cloud"
    assert VERIFIED == ["local", "cloud"]


def test_both_fail_returns_last_verified_with_verify_failed():
    """When neither lane passes, the last verified result is returned with verify passed False."""
    router = FakeRouter({"local": "fail", "cloud": "fail"}, delays={"local": 0.1})
    result = race(router, make_request(), None, verify_run=FakeVerifyRun)
    assert result["verify"]["passed"] is False
    assert VERIFIED == ["cloud", "local"]


def test_local_raises_error_cloud_wins():
    """If local raises RouterError, the cloud result should still be able to win."""
    router = FakeRouter({"local": RouterError("no node"), "cloud": "pass"}, delays={"cloud": 0.3})
    result = race(router, make_request(), None, verify_run=FakeVerifyRun)
    assert result["lane"] == "cloud"
    assert "local: no node" in result["race"]["errors"]


def test_both_raise_router_error_raises_router_error():
    """If every lane fails with RouterError, race() raises a RouterError describing that fact."""
    router = FakeRouter(
        {"local": RouterError("no local"), "cloud": RouterError("no cloud")},
        delays={"local": 0.1},
    )
    with pytest.raises(RouterError, match="^race: no lane answered"):
        race(router, make_request(), None, verify_run=FakeVerifyRun)


def test_privacy_error_counts_as_failed_lane_not_crash():
    """A PrivacyError on one lane is treated as that lane failing, not as an unhandled crash."""
    router = FakeRouter(
        {"local": netguard.PrivacyError("leak"), "cloud": "pass"},
        delays={"cloud": 0.3},
    )
    result = race(router, make_request(), None, verify_run=FakeVerifyRun)
    assert result["lane"] == "cloud"
    assert any(err.startswith("local: ") for err in result["race"]["errors"])


def test_router_receives_both_lanes():
    """Verify that the router is called for both local and cloud lanes."""
    router = FakeRouter({"local": "pass", "cloud": "pass"}, delays={"local": 0.05, "cloud": 0.05})
    race(router, make_request(), None, verify_run=FakeVerifyRun)
    assert set(router.lanes_called) == {"local", "cloud"}
