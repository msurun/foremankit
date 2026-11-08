"""Regression tests for atomic state persistence across processes.
Coordinate competing updates explicitly so lost writes are reproducible.
"""
from __future__ import annotations

import multiprocessing
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock

import pytest

from foremankit import state
from foremankit.agent_lock import git_lock

JOIN_TIMEOUT_S = 60  # Bound child waits (spawn + import is slow under a loaded suite) so failures cannot hang the runner.


def _wait(event):
    assert event.wait(JOIN_TIMEOUT_S), "Child coordination timed out"


def _first_update(path, entered, release):
    def change(data):
        """Increment one counter and preserve the other process key."""
        entered.set()
        _wait(release)
        data["first"] = True
        data["count"] = data.get("count", 0) + 1
    state.StateStore(path).update(change)


def _second_update(path, entered, release):
    _wait(entered)
    original_lock = git_lock

    @contextmanager
    def coordinated_lock(identity):
        """Release the first writer before waiting for its transaction lock."""
        release.set()
        with original_lock(identity):
            yield

    state.git_lock = coordinated_lock
    def change(data):
        """Increment one counter and preserve the other process key."""
        data["second"] = True
        data["count"] = data.get("count", 0) + 1
    state.StateStore(path).update(change)
    release.set()


def run_competing_updates(path):
    """Run two updates with the first paused after reading its snapshot."""
    context = multiprocessing.get_context("spawn")
    entered, release = context.Event(), context.Event()
    first = context.Process(target=_first_update, args=(path, entered, release))
    second = context.Process(target=_second_update, args=(path, entered, release))
    first.start()
    second.start()
    try:
        first.join(JOIN_TIMEOUT_S)
        second.join(JOIN_TIMEOUT_S)
        assert first.exitcode == 0
        assert second.exitcode == 0
    finally:
        first.terminate() if first.is_alive() else None
        second.terminate() if second.is_alive() else None
        first.join(JOIN_TIMEOUT_S)
        second.join(JOIN_TIMEOUT_S)


def test_process_updates_preserve_keys_and_counters(tmp_path: Path) -> None:
    """Independent process changes must survive in the same JSON object."""
    path = tmp_path / "state.json"
    run_competing_updates(path)
    assert state.StateStore(path).load() == {"first": True, "second": True, "count": 2}


def test_temporary_paths_are_unique(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Repeated saves must exclusively create different temporary files."""
    replace = Mock()
    monkeypatch.setattr(state.os, "replace", replace)
    store = state.StateStore(tmp_path / "state.json")
    assert store.update(lambda data: "result") == "result"
    store._save({})
    assert replace.call_args_list[0].args[0] != replace.call_args_list[1].args[0]


def test_failed_replacement_cleans_temporary_files(tmp_path, monkeypatch) -> None:
    """A replacement failure reaches the caller without leaving temporary files."""
    monkeypatch.setattr(state.os, "replace", Mock(side_effect=PermissionError("denied")))
    with pytest.raises(PermissionError, match="denied"):
        state.StateStore(tmp_path / "state.json").update(lambda data: data.update(key=True))
    assert list(tmp_path.iterdir()) == []

