"""Race mode (routing.yaml local_lane.race, default off): one task with a check runs on the local lane and the cloud
lane at the same time; the first answer that passes the check wins and the other is dropped. Checks run one after the
other in the calling thread, so two answers never touch the target file at once.
"""

from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from . import netguard
from .postcheck import VerifyRun
from .records import RouterError, TaskRequest, VerifySpec

if TYPE_CHECKING:
    from .router import Router


LANES = ("local", "cloud")


def race(router: Router, request: TaskRequest, spec: VerifySpec, verify_run: Any = VerifyRun) -> dict[str, Any]:
    """Run the same task on both lanes concurrently and return the first result that passes verification.

    If no lane passes, return the last result produced (its verify report says it failed).
    If no lane produced any result, raise RouterError. The losing call is not waited for.
    """
    pool = ThreadPoolExecutor(max_workers=len(LANES))
    lane_by_future = {pool.submit(router.run_chain, replace(request, lane=lane)): lane for lane in LANES}
    try:
        return _first_verified(router, lane_by_future, spec, verify_run)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def _first_verified(router: Router, lane_by_future: dict[Future, str], spec: VerifySpec,
                    verify_run: Any) -> dict[str, Any]:
    """Check the answers in the order they arrive; the first that passes wins, else the last one is returned."""
    errors: list[str] = []
    last_result: dict[str, Any] | None = None
    for future in as_completed(lane_by_future):
        result = _answer(future, lane_by_future[future], errors)
        if result is None:
            continue
        verify_run(router, result, spec).execute()
        last_result = result
        if result["verify"]["passed"]:
            return result
    if last_result is None:
        raise RouterError("race: no lane answered: " + "; ".join(errors))
    return last_result


def _answer(future: Future, lane: str, errors: list[str]) -> dict[str, Any] | None:
    """The lane's result stamped with race metadata, or None (and the reason in `errors`) when the lane failed."""
    try:
        result = future.result()
    except (RouterError, netguard.PrivacyError) as error:
        errors.append(f"{lane}: {error}")
        return None
    result["race"] = {"lane": lane, "errors": list(errors)}
    return result
