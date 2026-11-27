"""Local lane: send delegated work to the own local-LLM nodes first, or to one named node.

Settings live in routing.yaml `local_lane` (local_first, kinds, node_slots, race).
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from .nodes import Node
from .records import RouterError

# Kinds eligible for the local lane by default
DEFAULT_KINDS = ("bulk_code", "quick", "summarize")

# Case-insensitive names that refer to the self node
SELF_ALIASES = frozenset({"me", "self"})

# Pool identifier used for local entries
POOL = "llm"

# Valid lane names
LANES = ("", "local", "cloud")


def lane_settings(routing: Mapping[str, Any]) -> dict[str, Any]:
    """Return the local_lane settings dict, or an empty dict if absent."""
    return dict(routing.get("local_lane") or {})


def lane_kinds(routing: Mapping[str, Any]) -> tuple[str, ...]:
    """Return the kinds eligible for local lane, defaulting to DEFAULT_KINDS."""
    return tuple(lane_settings(routing).get("kinds") or DEFAULT_KINDS)


def is_local(entry: Any) -> bool:
    """Return True if the entry refers to the local pool.

    An entry like "llm" or "llm@legion" is local; "groq" or "gemini:flash" is not.
    """
    prefix = str(entry).partition(":")[0].partition("@")[0]
    return prefix == POOL


def local_first(
    routing: Mapping[str, Any],
    kind: str,
    sensitivity: str,
    chain: Sequence[str],
) -> list[str]:
    """Return the chain with local entries moved to the front, or the chain unchanged.

    Local-first is applied only when the setting is enabled, sensitivity is normal,
    and the kind is in the lane kinds. Otherwise the chain is returned unchanged.
    """
    settings = lane_settings(routing)
    if not settings.get("local_first", True):
        return list(chain)
    if sensitivity != "normal":
        return list(chain)
    if kind not in lane_kinds(routing):
        return list(chain)
    local_entries = [entry for entry in chain if is_local(entry)]
    if not local_entries:
        local_entries = [POOL]
    non_local_entries = [entry for entry in chain if not is_local(entry)]
    return local_entries + non_local_entries


def restrict_lane(chain: Sequence[str], lane: str) -> list[str]:
    """Return the chain filtered to the requested lane.

    lane "" returns the full chain, "local" returns local entries (or [POOL] if none),
    "cloud" returns non-local entries. Any other value raises RouterError.
    """
    if lane == "":
        return list(chain)
    if lane == "local":
        local_entries = [entry for entry in chain if is_local(entry)]
        return local_entries if local_entries else [POOL]
    if lane == "cloud":
        return [entry for entry in chain if not is_local(entry)]
    raise RouterError(f"lane must be one of {LANES}, not {lane!r}")


def resolve_node(nodes: Sequence[Node], name: str) -> Node:
    """Return the node matching the given name, or the self node for SELF_ALIASES.

    Raises RouterError if no matching node is found.
    """
    lookup = name.lower()
    if lookup in SELF_ALIASES:
        for node in nodes:
            if node.is_self:
                return node
        raise RouterError(
            f"unknown node {name!r}; known: me, "
            + ", ".join(sorted(node.name for node in nodes))
        )
    for node in nodes:
        if node.name.lower() == lookup:
            return node
    raise RouterError(
        f"unknown node {name!r}; known: me, "
        + ", ".join(sorted(node.name for node in nodes))
    )


def pinned_chain(nodes: Sequence[Node], name: str, sensitivity: str) -> list[str]:
    """Return a single-entry chain pinned to the named node, or raise RouterError.

    The node must accept the given sensitivity level, otherwise the call is refused.
    """
    node = resolve_node(nodes, name)
    if not node.accepts(sensitivity):
        raise RouterError(
            f"refused: node {node.name!r} accepts data up to {node.accept!r}, "
            f"this task is {sensitivity!r}; choose another node"
        )
    return [node.entry]


def node_slots(routing: Mapping[str, Any], node_name: str) -> int:
    """Return the slot count for the named node, defaulting to 1.

    Looks up node_slots in routing, falling back to "default" then 1.
    The result is clamped to zero.
    """
    slots = lane_settings(routing).get("node_slots") or {}
    value = slots.get(node_name, slots.get("default", 1))
    return max(0, int(value))


def race_enabled(
    routing: Mapping[str, Any],
    kind: str,
    sensitivity: str,
    requested: bool = False,
) -> bool:
    """Return True if racing is enabled for this kind and sensitivity.

    Racing requires either an explicit request or the race setting to be true,
    normal sensitivity, and the kind to be in the lane kinds.
    """
    if not (requested or bool(lane_settings(routing).get("race", False))):
        return False
    if sensitivity != "normal":
        return False
    return kind in lane_kinds(routing)
