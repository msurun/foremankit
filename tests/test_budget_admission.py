"""Budget admission holds estimated USD until usage is known.
Exercise hard stops, concurrent reservations, and cleanup without network calls.
"""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import Mock

import pytest

from foremankit import budget
from foremankit.chain import ChainRun
from foremankit.records import TaskRequest
from foremankit.state import StateStore

NOW_S = 1_000_000.0
CAPS = {"daily_usd": 1.0, "monthly_usd": 1.0}
ESTIMATE_USD = 0.6


@pytest.mark.parametrize("period", ["daily_usd", "monthly_usd"])
def test_a_zero_cap_rejects_a_zero_estimate(period):
    """Zero means spending is disabled, even before any usage is recorded."""
    assert budget.check({}, {period: 0}, NOW_S, 0) is not None


@pytest.mark.parametrize("period", ["daily_usd", "monthly_usd"])
def test_a_fully_spent_cap_rejects_a_zero_estimate(period):
    """An admission probe cannot bypass an exhausted cap."""
    state = {}
    budget.record(state, NOW_S, 1.0)
    assert budget.check(state, {period: 1.0}, NOW_S, 0) is not None


def test_an_orchestrator_zero_cap_rejects_a_zero_estimate():
    """The gateway's zero estimate must still respect its category's cap."""
    assert budget.check({}, {"orchestrator_daily_usd": 0}, NOW_S, 0,
                        budget.ORCHESTRATOR) is not None


def test_concurrent_estimates_admit_only_one_call(tmp_path):
    """The shared store serializes admission before either request records spend."""
    store = StateStore(tmp_path / "state.json")
    barrier = Barrier(2)

    def try_reserving():
        """Start together and report whether this worker obtained the budget."""
        barrier.wait()
        try:
            budget.reserve(store, CAPS, NOW_S, ESTIMATE_USD)
            return True
        except budget.BudgetExceeded:
            return False

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(try_reserving)
        second = executor.submit(try_reserving)
        assert sorted([first.result(), second.result()]) == [False, True]


def test_an_expired_reservation_does_not_block_admission(tmp_path):
    """A crashed process cannot hold budget past the expiry time in seconds."""
    store = StateStore(tmp_path / "state.json")
    budget.reserve(store, CAPS, NOW_S, ESTIMATE_USD)
    later = NOW_S + budget.RESERVATION_TTL_S
    assert budget.check(store.load(), CAPS, later, ESTIMATE_USD) is None


def test_recording_settles_the_estimate_with_actual_spend(tmp_path):
    """Settlement replaces the hold atomically, so the estimate is not counted twice."""
    store = StateStore(tmp_path / "state.json")
    with budget.admission(store, CAPS, NOW_S, ESTIMATE_USD):
        store.update(lambda state: budget.record(state, NOW_S, 0.2))
        assert budget.check(store.load(), CAPS, NOW_S, 0.8) is None
    assert budget.spent(store.load(), NOW_S) == (0.2, 0.2)


def test_a_failed_chain_call_releases_its_reservation(make_router):
    """Unexpected exceptions must not leave the next request's budget blocked."""
    router = make_router()
    router.routing["budget"] = CAPS.copy()
    chain = ChainRun(router, TaskRequest("review", "review"))
    candidate = Mock()
    candidate.provider.free = False
    candidate.price = {"output": 1_000_000}
    candidate.send_max = ESTIMATE_USD
    router.caller.call = Mock(side_effect=RuntimeError("send failed"))
    with pytest.raises(RuntimeError, match="send failed"):
        chain._call_with_budget(candidate)
    assert router.store.load()["budget_reservations"] == {}

