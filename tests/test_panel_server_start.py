"""Verify startup failures reach the panel and model sizes predict GPU fit.

All processes, clocks and GPU queries are simulated so no model or GPU is needed.
"""
import json
from pathlib import Path
from subprocess import DEVNULL, CompletedProcess
from unittest.mock import Mock

import pytest

from foremankit import panel


@pytest.fixture
def startup(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Use fake launch, process checks and a clock that advances without sleeping."""
    monkeypatch.setattr(panel.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(panel.subprocess, "run", Mock(return_value=CompletedProcess([], 0)))
    monkeypatch.setattr(panel, "server_process_running", Mock(return_value=True))
    monkeypatch.setattr(panel.time, "monotonic", Mock(side_effect=range(100)))
    monkeypatch.setattr(panel.time, "sleep", Mock())
    return tmp_path / panel.SERVER_LOG


def test_a_living_server_keeps_the_loading_message(startup: Path) -> None:
    """A process surviving the entire grace period is still allowed to load."""
    assert "loading takes about a minute" in panel.start_server("model.gguf")
    assert panel.time.sleep.call_count == panel.SERVER_START_GRACE_S - 1


def test_a_detached_server_does_not_inherit_host_pipes(startup: Path) -> None:
    """The host can finish reading its pipes while the hidden server keeps running."""
    panel.start_server("model.gguf")
    launch_options = panel.subprocess.run.call_args.kwargs
    assert launch_options["stdin"] == DEVNULL
    assert launch_options["stdout"] == DEVNULL
    assert launch_options["stderr"] == DEVNULL


def test_startup_polling_is_bounded_to_twelve_seconds(startup: Path) -> None:
    """A surviving process returns promptly without waiting for model loading."""
    panel.start_server("model.gguf")
    assert panel.SERVER_START_GRACE_S <= 12
    assert sum(call.args[0] for call in panel.time.sleep.call_args_list) <= 12


def test_a_process_that_dies_reports_failure(startup: Path, monkeypatch) -> None:
    """A process disappearing after it was observed must not look successful."""
    monkeypatch.setattr(panel, "server_process_running", Mock(side_effect=[True, False]))
    with pytest.raises(ValueError, match="modelu"):
        panel.start_server("model.gguf")


def test_a_process_that_never_appears_reports_failure(startup: Path, monkeypatch) -> None:
    """An absent child is tolerated only until the grace period expires."""
    monkeypatch.setattr(panel, "server_process_running", Mock(return_value=False))
    with pytest.raises(ValueError, match="modelu"):
        panel.start_server("model.gguf")


def test_delayed_process_creation_is_allowed(startup: Path, monkeypatch) -> None:
    """PowerShell may take a poll to create the actual server."""
    running = Mock(side_effect=[False, True] + [True] * panel.SERVER_START_GRACE_S)
    monkeypatch.setattr(panel, "server_process_running", running)
    assert "starting model.gguf" in panel.start_server("model.gguf")


def test_memory_failure_is_json_with_three_meaningful_lines(startup: Path, capsys) -> None:
    """A real quick action exposes the cause and stderr tail as JSON error text."""
    error_path = Path(f"{startup}.err")
    panel.time.sleep.side_effect = lambda seconds: error_path.write_text(
        "old\n\ncudaMalloc failed: out of memory\n\nfailed to load model\nlast\n",
        encoding="utf-8")
    panel.main(["start-server", "--model", "model.gguf"])
    error = json.loads(capsys.readouterr().out)["error"]
    assert error.splitlines() == [
        ("Za mało pamięci GPU na ten model; "
         "wybierz model oznaczony jako dostrojony albo mniejszy."),
        "cudaMalloc failed: out of memory", "failed to load model", "last"]


@pytest.mark.parametrize("marker", panel.SERVER_FAILURE_MARKERS)
def test_stdout_failure_markers_are_reported(startup: Path, marker: str) -> None:
    """Both redirected streams can contain llama's model-loading errors."""
    panel.time.sleep.side_effect = lambda seconds: startup.write_text(marker, encoding="utf-8")
    with pytest.raises(ValueError):
        panel.start_server("model.gguf")


def test_old_failure_logs_do_not_poison_a_new_launch(startup: Path) -> None:
    """Output from an earlier failed model is cleared before the next launch."""
    Path(f"{startup}.err").write_text("out of memory", encoding="utf-8")
    assert "starting model.gguf" in panel.start_server("model.gguf")


@pytest.mark.parametrize(("entry", "memory", "expected"), [
    ({"size_gb": 10}, 11.5, True),
    ({"size_gb": 10}, 11.4, False),
    ({"size_gb": 100, "tuned": True, "ncmoe": 0}, 8, True),
    ({"size_gb": 100, "tuned": True, "ncmoe": None}, 8, False),
    ({"size_gb": 1}, None, None),
    ({"size_gb": 100, "tuned": True, "ncmoe": 10}, None, None),
])
def test_model_fit_accounts_for_overhead_and_offload(entry, memory, expected) -> None:
    """Size estimates include overhead; known expert offload overrides the size."""
    assert panel.model_fits(entry, memory) is expected


def test_models_query_gpu_total_once(monkeypatch, tmp_path: Path) -> None:
    """Every listed model receives a fit estimate from one MiB measurement."""
    (tmp_path / "first.gguf").write_bytes(b"x")
    (tmp_path / "second.gguf").write_bytes(b"x")
    monkeypatch.setattr(panel, "LLAMA", tmp_path)
    monkeypatch.delenv("FOREMANKIT_MODELS_DIR", raising=False)
    monkeypatch.delenv("FOREMANKIT_STRATA_MODELS", raising=False)
    monkeypatch.setattr(panel, "load_profiles", lambda: ({}, "machine"))
    query = Mock(return_value=CompletedProcess([], 0, stdout="8192\n"))
    monkeypatch.setattr(panel.subprocess, "run", query)
    first, second = panel.list_models()
    assert first["fits"] is True and second["fits"] is True
    query.assert_called_once_with(
        ["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
        capture_output=True, text=True, check=False, timeout=panel.PROBE_TIMEOUT_S)


@pytest.mark.parametrize("result", [
    CompletedProcess([], 1, stdout=""), CompletedProcess([], 0, stdout="invalid"),
    CompletedProcess([], 0, stdout=""), FileNotFoundError("no nvidia-smi"),
])
def test_unavailable_gpu_memory_is_unknown(monkeypatch, result) -> None:
    """Missing utilities and unusable readings leave fit unknown."""
    query = Mock(side_effect=result) if isinstance(result, Exception) else Mock(return_value=result)
    monkeypatch.setattr(panel.subprocess, "run", query)
    assert panel.gpu_memory_gib() is None


def test_slots_reach_the_launcher_and_the_router(startup: Path, monkeypatch, tmp_path: Path) -> None:
    """The chosen slot count becomes -Slots N and is recorded for this machine's max_concurrent."""
    monkeypatch.setattr(panel, "state_dir", lambda: tmp_path)
    assert "with 2 slot(s)" in panel.start_server("model.gguf", slots=2)
    command = panel.subprocess.run.call_args.args[0][-1]
    assert "'-Slots','2'" in command
    assert json.loads((tmp_path / panel.LAUNCH_SLOTS_FILE).read_text(encoding="utf-8"))["slots"] == 2


def test_thinking_is_on_by_default_and_off_passes_no_think() -> None:
    """Thinking stays on unless the operator picks it off; off adds -NoThink to the launcher."""
    assert "'-NoThink'" in panel.launcher_arguments("m.gguf", False, 4, think=False)
    assert "'-NoThink'" not in panel.launcher_arguments("m.gguf", False, 4)


@pytest.mark.parametrize("slots", [0, -1, panel.SLOTS_MAX + 1])
def test_slots_out_of_range_are_refused_before_launch(startup: Path, slots: int) -> None:
    """A bad slot count is a panel error, and no server is started."""
    with pytest.raises(ValueError, match="slots"):
        panel.start_server("model.gguf", slots=slots)
    panel.subprocess.run.assert_not_called()


def test_launched_slots_set_local_max_concurrent(monkeypatch, tmp_path: Path) -> None:
    """Without an explicit nodes.yaml value the router follows the recorded launch slots."""
    from foremankit import nodes
    monkeypatch.setattr(nodes, "state_dir", lambda: tmp_path)
    (tmp_path / nodes.LAUNCH_SLOTS_FILE).write_text('{"slots": 3}', encoding="utf-8")
    assert nodes.build_nodes(None, {"max_concurrent": 1})[0].max_concurrent == 3
    (tmp_path / nodes.LAUNCH_SLOTS_FILE).write_text("broken", encoding="utf-8")
    assert nodes.build_nodes(None, {"max_concurrent": 1})[0].max_concurrent == 1
