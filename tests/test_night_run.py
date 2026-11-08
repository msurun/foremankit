"""
Tests for ForemanKit's night_run module.

The tests verify that the night‑run state file is respected and that the
decision logic in `should_continue` behaves correctly for all edge cases.
"""
from __future__ import annotations

import multiprocessing
import time
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock

import pytest

import foremankit.night_run as night
from foremankit.agent_lock import git_lock


@pytest.fixture
def state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Redirect the night‑run state directory to a temporary location."""
    monkeypatch.setenv("FOREMANKIT_STATE_DIR", str(tmp_path))
    return tmp_path


def test_off_by_default_when_no_state_file(state_dir):
    enabled, reason = night.should_continue()
    assert not enabled
    assert reason == "off"


def test_should_continue_true_when_enabled_and_local_drives(state_dir, monkeypatch):
    night.start_night(until=time.time() + 1000, max_continues=10, done_file="does_not_exist")
    monkeypatch.setattr(night, "local_drives", lambda: True)
    enabled, reason = night.should_continue()
    assert enabled
    assert reason == "ok"


def test_should_continue_fails_when_no_local_drive(state_dir, monkeypatch):
    night.start_night(until=time.time() + 1000, max_continues=10, done_file="")
    monkeypatch.setattr(night, "local_drives", lambda: False)
    enabled, reason = night.should_continue()
    assert not enabled
    assert reason == "drives"


def test_should_continue_fails_when_done_file_exists(state_dir, monkeypatch):
    done_path = state_dir / "done.marker"
    done_path.touch()
    night.start_night(until=time.time() + 1000, max_continues=10, done_file=str(done_path))
    monkeypatch.setattr(night, "local_drives", lambda: True)
    enabled, reason = night.should_continue()
    assert not enabled
    assert reason == "done"


def test_should_continue_fails_when_limit_reached(state_dir, monkeypatch):
    night.start_night(until=time.time() + 1000, max_continues=2, done_file="")
    monkeypatch.setattr(night, "local_drives", lambda: True)
    assert night.record_continue() == 1
    assert night.record_continue() == 2
    enabled, reason = night.should_continue()
    assert not enabled
    assert reason == "limit"


def test_should_continue_fails_when_expired(state_dir, monkeypatch):
    past = time.time() - 10
    night.start_night(until=past, max_continues=10, done_file="")
    monkeypatch.setattr(night, "local_drives", lambda: True)
    enabled, reason = night.should_continue()
    assert not enabled
    assert reason == "expired"


def test_stop_night_disables(state_dir, monkeypatch):
    night.start_night(until=time.time() + 1000, max_continues=5, done_file="dummy")
    monkeypatch.setattr(night, "local_drives", lambda: True)
    pre_enabled, _ = night.should_continue()
    assert pre_enabled
    night.stop_night()
    post_enabled, reason = night.should_continue()
    assert not post_enabled
    assert reason == "off"


def test_record_continue_updates_state(state_dir):
    night.start_night(until=time.time() + 1000, max_continues=10, done_file="")
    first = night.record_continue()
    second = night.record_continue()
    assert first == 1
    assert second == 2
    state = night.read_night()
    assert isinstance(state, dict)
    assert state.get("count") == 2


JOIN_TIMEOUT_S = 60  # Bound cross-process coordination in seconds (spawn + import is slow under a loaded suite).


def _continue_paused(directory, entered, release):
    import os
    os.environ["FOREMANKIT_STATE_DIR"] = str(directory)
    original_read = night.read_night
    def paused_read():
        """Pause after taking the snapshot to expose stale writes."""
        snapshot = original_read()
        entered.set()
        assert release.wait(JOIN_TIMEOUT_S)
        return snapshot
    night.read_night = paused_read
    night.record_continue()


def _competing_night_write(directory, entered, release, stop):
    import os
    os.environ["FOREMANKIT_STATE_DIR"] = str(directory)
    assert entered.wait(JOIN_TIMEOUT_S)
    original_lock = git_lock
    @contextmanager
    def coordinated_lock(identity):
        """Release the snapshot reader before acquiring the writer lock."""
        release.set()
        with original_lock(identity):
            yield
    night.git_lock = coordinated_lock
    if stop:
        night.stop_night()
    else:
        night.record_continue()
    release.set()


def _race_night_writers(directory, stop):
    context = multiprocessing.get_context("spawn")
    entered, release = context.Event(), context.Event()
    first = context.Process(target=_continue_paused, args=(directory, entered, release))
    second = context.Process(target=_competing_night_write,
                             args=(directory, entered, release, stop))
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


def test_concurrent_continuations_preserve_all_keys(state_dir):
    """Concurrent increments keep both counts and all unrelated state keys."""
    expected = {"enabled": True, "until": 500, "count": 0, "max_continues": 10,
                "done_file": "marker", "context_stop": True, "custom": {"key": "value"}}
    night._write_night(expected)
    _race_night_writers(state_dir, False)
    assert night.read_night() == {**expected, "count": 2}


def test_stop_cannot_be_undone_by_a_stale_continuation(state_dir):
    """Stopping during a continuation leaves the persisted run disabled."""
    night.start_night(500, 10, "marker")
    _race_night_writers(state_dir, True)
    assert night.read_night()["enabled"] is False


@pytest.mark.parametrize("contents", [None, "broken json", "[]"])
def test_unusable_state_is_not_overwritten_by_continuation(state_dir, contents):
    """Missing and invalid state require recovery rather than a count-only write."""
    path = state_dir / night.NIGHT_FILE
    _prepare_unusable_state(path, contents)
    with pytest.raises(ValueError, match="restart"):
        night.record_continue()
    assert _read_optional_text(path) == contents


def _read_optional_text(path):
    return path.read_text() if path.exists() else None


def _prepare_unusable_state(path, contents):
    if contents is not None:
        path.write_text(contents)


@pytest.mark.parametrize("operation", [night.stop_night, night.record_continue])
def test_night_persistence_failures_reach_callers(state_dir, monkeypatch, operation):
    """Failed persistence must not report a successful stop or continuation."""
    night.start_night(500, 10, "")
    monkeypatch.setattr(night.os, "replace", Mock(side_effect=PermissionError("denied")))
    with pytest.raises(PermissionError, match="denied"):
        operation()


@pytest.mark.parametrize("base", ["https://server/v1", "https://server/v1/"])
def test_kaggle_probes_the_models_endpoint(monkeypatch, base):
    """Bare and versioned server URLs both probe the models resource."""
    monkeypatch.setenv("FOREMANKIT_NODE_KAGGLE_LAN", base)
    monkeypatch.setenv("KAGGLE_LLM_KEY", "secret")
    ping = Mock(return_value=True)
    monkeypatch.setattr(night.utils, "ping_endpoint", ping)
    assert night._check_kaggle_tunnel()
    ping.assert_called_once_with("https://server/v1/models", "secret", retries=3, backoff=0.3)
