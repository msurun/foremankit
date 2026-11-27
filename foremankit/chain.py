"""Walk task sources until one answers, deferring busy sources to a last pass.

Apply source and vendor exclusions before any candidate can receive the task.
"""
from __future__ import annotations

import secrets
from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime
from typing import TYPE_CHECKING, Any

from . import budget, delegation, local_lane, netguard, prompting, reasoning
from .price_order import order_by_price
from .records import (
    MAX_OUTPUT_CAP,
    MIN_OUTPUT_TOKENS,
    SENSITIVITIES,
    CallContext,
    Candidate,
    RouterError,
    TaskRequest,
)
from .resume import Resume, load_resume, prompt_fingerprint, resumed_id
from .selection import estimate_seconds, unsuited_reason
from .vendors import VENDOR_PREFIX, different_vendor, vendor_of_provider

if TYPE_CHECKING:
    from .router import Router

OK, SKIP, DEFER = "ok", "skip", "defer"   # outcomes of trying one source
Outcome = tuple[str, Any]


def build_chain(routing: dict[str, Any], kind: str, sensitivity: str, escalate: bool) -> list[str]:
    """The sources to try, in order. Private tasks use only the private chain; internal ones add the local LLM:
    in front when the cheap pass is meant (free and private), behind when the strongest model is wanted."""
    chains = routing.get("chains") or {}
    if sensitivity == "private":
        return list(chains.get("private") or [])
    chain = list(routing.get("escalation") or chains[kind]) if escalate else list(chains[kind])
    if sensitivity != "internal":
        return chain
    local = list(chains.get("private", []))
    if escalate or kind == "hard_code":
        return chain + [entry for entry in local if entry not in chain]
    return local + [entry for entry in chain if entry not in local]


def parse_entry(entry: Any) -> tuple[str, str | None, str]:
    """'provider:alias' or 'llm@node' -> (provider name, alias or None, node name or '')."""
    name, _, alias = str(entry).partition(":")
    name, _, node_name = name.partition("@")
    return name, alias or None, node_name


def prepare_context(router: Router, request: TaskRequest) -> tuple[CallContext, list[str]]:
    """Validate the request and gather what every call of this task needs; also the notes shown with the result."""
    if request.sensitivity not in SENSITIVITIES:
        raise RouterError(f"sensitivity must be one of {SENSITIVITIES}")
    chains = router.routing.get("chains") or {}
    if request.kind not in chains:
        raise RouterError(f"unknown kind {request.kind!r}; use one of {sorted(chains)}")
    sensitivity = "private" if request.kind == "private" else request.sensitivity
    floor = int((router.routing.get("output_floor") or {}).get(request.kind, MIN_OUTPUT_TOKENS))
    max_out = max(MIN_OUTPUT_TOKENS, floor, min(int(request.max_output_tokens), MAX_OUTPUT_CAP))   # callers guess low
    level = reasoning.reasoning_level(router.routing, request.kind, sensitivity, request.escalate)
    files = prompting.read_context_files(router.routing, request.context_files or [], sensitivity != "normal")
    messages = prompting.build_messages(router.routing, request, files)
    ctx = CallContext(
        call_id=f"{datetime.now():%Y%m%d-%H%M%S}-{request.kind}-{secrets.token_hex(2)}", kind=request.kind,
        sensitivity=sensitivity, escalate=request.escalate,
        est_in=prompting.estimate_input_tokens(router.routing, messages), max_out=max_out, messages=messages,
        reasoning=reasoning.cap_for_large_output(router.routing, level, max_out), allow_cost=request.allow_cost,
        prompt_sha=prompt_fingerprint(messages), max_continuations=request.max_continuations)
    return ctx, reasoning.size_notes(router.routing, max_out)


class ChainRun:
    """One walk along the chain of one task. `exclude` = sources that must not serve it (the author, for a review)."""

    def __init__(self, router: Router, request: TaskRequest, exclude: tuple[str, ...] = ()):
        self.router = router
        self.exclude = exclude
        self.ctx, self.notes = prepare_context(router, request)
        self.resume = self._load_resume(request)
        pool = router.nodes()
        self.chain = ([self.resume.chain_entry] if self.resume else self._lane_chain(request, pool))
        self.attempts = 0
        self.nodes = {node.name: node for node in pool}
        self.skipped: list[str] = []
        self.deferred: list[str] = []

    def _lane_chain(self, request: TaskRequest, pool: list[Any]) -> list[str]:
        """The chain after the local-lane rules: a named `node` replaces it (refused when that node may not see the
        data), `lane` keeps only its local or only its cloud entries, local_first moves the local pool to the front."""
        if request.node:
            return local_lane.pinned_chain(pool, request.node, self.ctx.sensitivity)
        chain = local_lane.local_first(self.router.routing, self.ctx.kind, self.ctx.sensitivity, self._ordered_chain())
        return local_lane.restrict_lane(chain, request.lane)

    def _ordered_chain(self) -> list[str]:
        """The chain of the task; for the kinds listed under `price_order` in routing.yaml its paid entries are
        re-ordered by the estimated cost right now (DeepSeek's off-peak half price included)."""
        ctx, routing = self.ctx, self.router.routing
        chain = build_chain(routing, ctx.kind, ctx.sensitivity, ctx.escalate)
        setting = routing.get("price_order") or {}
        if ctx.escalate or ctx.kind not in (setting.get("kinds") or []):
            return chain
        return order_by_price(chain, self.router.providers, (ctx.est_in, ctx.max_out),
                              float(setting.get("tolerance", 0.2)))

    def _load_resume(self, request: TaskRequest) -> Resume | None:
        """The saved cut-off answer named by `continue_from` (it picks the source and the id of the finished file)."""
        if not request.continue_from:
            return None
        out_dir = self.router.out_dir()
        resume = load_resume(out_dir, request.continue_from, self.ctx)
        existing = {path.stem for path in out_dir.glob("*.md")}
        self.ctx = replace(self.ctx, call_id=resumed_id(resume.original_id, existing))
        return resume

    def _attempt_context(self) -> CallContext:
        """The context of the next call: every attempt gets its own id, so a later source cannot overwrite the partial
        answer file an earlier one left behind (<id>, <id>-a2, <id>-a3 ...)."""
        self.attempts += 1
        if self.attempts == 1:
            return self.ctx
        return replace(self.ctx, call_id=f"{self.ctx.call_id}-a{self.attempts}")

    def execute(self) -> dict[str, Any]:
        """The result of the first source that answers; raises when none does."""
        for entry in self._entries():
            status, payload = self._attempt(entry, wait=False)
            if status == OK:
                return self._finished(payload)
            if status == DEFER:
                self.deferred.append(entry)
            self.skipped.append(f"{entry}({payload})")
        return self._run_deferred()

    def _run_deferred(self) -> dict[str, Any]:
        """Nothing else worked: run the deferred sources (waiting for a free slot) instead of failing."""
        for entry in self.deferred:
            status, payload = self._attempt(entry, wait=True, force=True)
            self.skipped = [text for text in self.skipped if not text.startswith(f"{entry}(")]
            if status == OK:
                return self._finished(payload)
            reason = payload if status == SKIP else "timed out waiting for a free slot"
            self.skipped.append(f"{entry}({reason})")
        raise self._failure()

    def _finished(self, result: dict[str, Any]) -> dict[str, Any]:
        result["skipped"], result["notes"] = self.skipped, self.notes
        return result

    def _failure(self) -> Exception:
        if delegation.all_switched_off(self.router.store.load()):
            return RouterError(delegation.SWITCHED_OFF_MESSAGE)
        tried = "; ".join(self.skipped)
        if self.ctx.sensitivity != "normal":
            return netguard.PrivacyError(
                f"{self.ctx.sensitivity} task refused (fail closed): no eligible provider available. "
                f"Nothing was sent to any provider not allowed for {self.ctx.sensitivity} data. Tried: {tried}")
        return RouterError(f"no provider available for kind={self.ctx.kind}. Tried: {tried}")

    def _entries(self) -> Iterator[str]:
        """The chain entry `llm` is replaced, when it is reached, by the pool's nodes (fastest expected first)."""
        for entry in self.chain:
            if self._excluded(entry):
                continue
            source = str(entry).partition(":")[0]   # keeps the node of an explicit `llm@node` entry (that one is not expanded)
            if source == "llm":
                state = self.router.store.load()
                yield from (name for name in self.router.selector.llm_entries(self.ctx, state, self.skipped)
                            if not self._excluded(name))
            else:
                yield entry

    def _excluded(self, entry: str) -> bool:
        """Exclude named sources and vendors, including every node of an excluded pool."""
        provider_name, _, _ = parse_entry(entry)
        source = str(entry).partition(":")[0]
        if source in self.exclude or provider_name in self.exclude:
            return True
        vendor = vendor_of_provider(provider_name, self.router.providers)
        return any(not different_vendor(excluded.removeprefix(VENDOR_PREFIX), vendor)
                   for excluded in self.exclude if excluded.startswith(VENDOR_PREFIX))

    def _attempt(self, entry: str, wait: bool, force: bool = False) -> Outcome:
        """('ok', result) | ('skip', reason) | ('defer', reason). 'defer' = usable but not now: all its max_concurrent
        slots are busy, or the task is too long for a slow local model (providers.yaml `speed`). The first pass moves
        on to the next source; the last pass (force=True) runs the deferred ones."""
        name, alias, node_name = parse_entry(entry)
        provider = self.router.providers.get(name)
        if provider is None:
            return SKIP, "unknown"
        candidate = self.router.candidate_builder.build(provider, alias, self.ctx, self.nodes.get(node_name))
        if isinstance(candidate, str):
            return SKIP, candidate
        problem = (self._private_transport_problem(candidate) or self._suitability_problem(candidate, force)
                   or self._busy_problem(candidate, force))
        if problem:
            return problem
        return self._run_in_slot(candidate, wait)

    def _private_transport_problem(self, candidate: Candidate) -> Outcome | None:
        """Defence in depth: re-check the transport right before private data is sent."""
        if self.ctx.sensitivity != "private":
            return None
        provider = candidate.provider
        try:
            netguard.assert_private_ok(
                candidate.base_url, allow_public_endpoint=bool(provider.cfg.get("allow_public_endpoint")),
                resolver=self.router.resolver, warn=self.router.warn)
        except netguard.PrivacyError as error:
            return SKIP, str(error)
        return None

    def _suitability_problem(self, candidate: Candidate, force: bool) -> Outcome | None:
        """A slow local node only takes suitable kinds and sizes; a loan from a higher-priority laptop never takes a
        long task, even when forced, so its owner is not blocked."""
        speed = candidate.speed     # a local-LLM node brings its own measured speed (nodes.yaml)
        if speed and not force:
            policy = candidate.kinds if candidate.kinds is not None else (self.router.routing.get("llm") or {}).get("kinds")
            why = unsuited_reason(policy, self.ctx, speed)
            if why:
                return DEFER, why
        if candidate.loan_max_s:
            seconds = estimate_seconds(speed, self.ctx.est_in, self.ctx.max_out)
            if seconds > candidate.loan_max_s:
                return SKIP, (f"{candidate.endpoint}: task too long for a priority loan "
                              f"(~{seconds:.0f} s > {candidate.loan_max_s:.0f} s)")
        return None

    def _busy_problem(self, candidate: Candidate, force: bool) -> Outcome | None:
        """Another session or machine may have started a request on this node since the ranking looked at it. The node
        runs one request at a time, so a second one would just wait in its queue (and lose its prompt cache): ask once
        more right before sending and, on the first pass, move on to the next source. The last pass (force) waits."""
        node = self.nodes.get(candidate.node)
        if force or node is None:
            return None
        probe = self.router.prober.node(node, private=self.ctx.sensitivity == "private")
        return (DEFER, "busy: another request is using it") if self.router.prober.is_busy(probe) else None

    def _run_in_slot(self, candidate: Candidate, wait: bool) -> Outcome:
        slot = self.router.slots.get(candidate.key, candidate.limit)
        if slot is not None:
            acquired = slot.acquire(timeout=candidate.provider.timeout) if wait else slot.acquire(blocking=False)
            if not acquired:
                return DEFER, "busy: another request is using it"
        try:
            result = self._call_with_budget(candidate)
        finally:
            if slot is not None:
                slot.release()
        return (SKIP, result) if isinstance(result, str) else (OK, result)


    def _call_with_budget(self, candidate: Candidate) -> dict[str, Any] | str:
        """Reserve paid work immediately before sending, after any slot wait."""
        if candidate.provider.free:
            return self._call_candidate(candidate)
        estimate_usd = budget.worst_case_usd(candidate.price, self.ctx.est_in, candidate.send_max)
        budget_cfg = self.router.routing.get("budget") or {}
        try:
            with budget.admission(self.router.store, budget_cfg, self.router.clock(), estimate_usd):
                return self._call_candidate(candidate)
        except budget.BudgetExceeded as error:
            return str(error)

    def _call_candidate(self, candidate: Candidate) -> dict[str, Any] | str:
        """Send the next attempt with its optional saved answer."""
        return self.router.caller.call(candidate, self._attempt_context(),
                                       self.resume.seed() if self.resume else None)
