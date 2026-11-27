"""Tests for the local lane routing helpers in foremankit.local_lane."""
from __future__ import annotations

import pytest

from foremankit.local_lane import (
    local_first,
    node_slots,
    pinned_chain,
    race_enabled,
    resolve_node,
    restrict_lane,
)
from foremankit.nodes import Node
from foremankit.records import RouterError


def make_nodes() -> list[Node]:
    """Build the three fixed nodes used throughout these tests."""
    return [
        Node(name="legion", is_self=True, accept="private"),
        Node(name="elitedesk", accept="private"),
        Node(name="kaggle", accept="normal"),
    ]


def test_local_first_moves_local_entry_to_front() -> None:
    """A local pool entry is placed before cloud entries when eligible."""
    chain = ["agy:flash_low", "llm", "groq"]
    result = local_first({}, kind="bulk_code", sensitivity="normal", chain=chain)
    assert result == ["llm", "agy:flash_low", "groq"]


def test_local_first_preserves_relative_order_of_locals_and_clouds() -> None:
    """Multiple local entries keep their order and so do cloud entries."""
    chain = ["groq", "llm@elitedesk", "gemini:flash", "llm"]
    result = local_first({}, kind="bulk_code", sensitivity="normal", chain=chain)
    assert result == ["llm@elitedesk", "llm", "groq", "gemini:flash"]


def test_local_first_injects_default_pool_when_none_present() -> None:
    """When the chain has no local entry, the bare pool is added first."""
    result = local_first({}, kind="bulk_code", sensitivity="normal", chain=["groq"])
    assert result == ["llm", "groq"]


def test_local_first_is_disabled_for_internal_sensitivity() -> None:
    """Sensitive work bypasses local-first ordering."""
    chain = ["llm", "groq"]
    result = local_first({}, kind="bulk_code", sensitivity="internal", chain=chain)
    assert result == ["llm", "groq"]


def test_local_first_ignores_unlisted_kinds() -> None:
    """Kinds not in DEFAULT_KINDS skip local-first ordering."""
    chain = ["groq", "llm"]
    result = local_first({}, kind="hard_code", sensitivity="normal", chain=chain)
    assert result == ["groq", "llm"]


def test_local_first_respects_explicit_disable() -> None:
    """Setting local_first to False keeps the original order."""
    routing = {"local_lane": {"local_first": False}}
    chain = ["groq", "llm"]
    result = local_first(routing, kind="bulk_code", sensitivity="normal", chain=chain)
    assert result == ["groq", "llm"]


def test_local_first_uses_custom_kind_list() -> None:
    """Only the configured kinds trigger local-first reordering."""
    routing = {"local_lane": {"kinds": ["review"]}}
    reordered = local_first(routing, kind="review", sensitivity="normal", chain=["groq", "llm"])
    unchanged = local_first(routing, kind="bulk_code", sensitivity="normal", chain=["groq", "llm"])
    assert reordered == ["llm", "groq"]
    assert unchanged == ["groq", "llm"]


def test_restrict_empty_lane_returns_full_copy() -> None:
    """An empty lane string returns the chain unchanged but as a new list."""
    chain = ["groq", "llm"]
    result = restrict_lane(chain, "")
    assert result == chain
    assert result is not chain


def test_restrict_local_lane_keeps_local_entries() -> None:
    """The local lane returns only entries pointing at the local pool."""
    chain = ["groq", "llm@elitedesk", "gemini:flash", "llm"]
    result = restrict_lane(chain, "local")
    assert result == ["llm@elitedesk", "llm"]


def test_restrict_local_lane_falls_back_to_pool() -> None:
    """When no local entry exists, the lane defaults to the bare pool."""
    result = restrict_lane(["groq"], "local")
    assert result == ["llm"]


def test_restrict_cloud_lane_drops_local_entries() -> None:
    """The cloud lane filters out everything pointing at the local pool."""
    chain = ["groq", "llm@elitedesk", "gemini:flash", "llm"]
    result = restrict_lane(chain, "cloud")
    assert result == ["groq", "gemini:flash"]


def test_restrict_unknown_lane_raises() -> None:
    """An unrecognised lane name is rejected with RouterError."""
    with pytest.raises(RouterError, match="lane must be one of"):
        restrict_lane(["llm"], "bogus")


def test_resolve_node_aliases_and_case_insensitive_names() -> None:
    """Self aliases and node names resolve regardless of case."""
    nodes = make_nodes()
    assert resolve_node(nodes, "me") == nodes[0]
    assert resolve_node(nodes, "SELF") == nodes[0]
    assert resolve_node(nodes, "ELITEDESK") == nodes[1]


def test_resolve_node_unknown_name_lists_known_nodes() -> None:
    """Missing nodes raise RouterError listing every known name."""
    nodes = make_nodes()
    with pytest.raises(RouterError) as exc_info:
        resolve_node(nodes, "nope")
    message = str(exc_info.value)
    assert "known: me" in message
    assert "kaggle" in message


def test_pinned_chain_selects_elitedesk_for_private() -> None:
    """Pinning to elitedesk is allowed for private work."""
    nodes = make_nodes()
    result = pinned_chain(nodes, "elitedesk", "private")
    assert result == ["llm@elitedesk"]


def test_pinned_chain_refuses_insufficient_privacy() -> None:
    """Pinning is refused when the node cannot accept the sensitivity."""
    nodes = make_nodes()
    with pytest.raises(RouterError, match="refused"):
        pinned_chain(nodes, "kaggle", "internal")


def test_pinned_chain_allows_matching_sensitivity() -> None:
    """Pinning to kaggle works for work at or below its accepted level."""
    nodes = make_nodes()
    result = pinned_chain(nodes, "kaggle", "normal")
    assert result == ["llm@kaggle"]


def test_node_slots_default_is_one() -> None:
    """With no routing, every node gets one slot."""
    assert node_slots({}, "legion") == 1


def test_node_slots_reads_default_and_override() -> None:
    """Per-node slots override the default entry."""
    routing = {"local_lane": {"node_slots": {"default": 2, "kaggle": 4}}}
    assert node_slots(routing, "legion") == 2
    assert node_slots(routing, "kaggle") == 4


def test_node_slots_clamps_negative_default_to_zero() -> None:
    """A negative default is clamped down to zero."""
    routing = {"local_lane": {"node_slots": {"default": -3}}}
    assert node_slots(routing, "legion") == 0


def test_race_disabled_by_default() -> None:
    """Without configuration, racing is off."""
    assert race_enabled({}, kind="bulk_code", sensitivity="normal") is False


def test_race_enabled_by_setting_for_eligible_kind() -> None:
    """A true race setting enables racing for the listed kinds."""
    routing = {"local_lane": {"race": True}}
    assert race_enabled(routing, kind="bulk_code", sensitivity="normal") is True


def test_race_ignored_for_sensitive_work_even_if_requested() -> None:
    """Sensitive work never races, even when explicitly requested."""
    assert race_enabled({}, kind="bulk_code", sensitivity="internal", requested=True) is False


def test_race_requested_overrides_empty_config() -> None:
    """An explicit request turns racing on for eligible kinds."""
    assert race_enabled({}, kind="quick", sensitivity="normal", requested=True) is True
