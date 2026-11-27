"""Tests for foremankit.strata: discovery of the Strata launcher and its model folders.

Every test runs against tmp_path folders and fake subprocess functions, so no
real Strata process is ever started. A fake subprocess layer records the args
and kwargs it receives so the assertions can inspect them.

The package lives in the sibling ForemanKit folder and is not installed, so the
test adds that folder to sys.path before importing it.
"""
import subprocess
import sys
from pathlib import Path

import pytest

# The package is a sibling folder of tests/, not an installed distribution.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "ForemanKit"))

from foremankit import strata


class FakePopen:
    """A stand-in for subprocess.Popen that records how it was called."""

    def __init__(self):
        self.calls = []

    def __call__(self, command, **kwargs):
        """Record the call; return a dummy handle the caller never inspects."""
        self.calls.append((command, kwargs))
        return object()


class FakeRun:
    """A stand-in for subprocess.run that records calls and can raise a timeout."""

    def __init__(self, timeout=False):
        self.calls = []
        self.timeout = timeout

    def __call__(self, command, **kwargs):
        """Record the call; raise TimeoutExpired when configured to."""
        self.calls.append((command, kwargs))
        if self.timeout:
            raise subprocess.TimeoutExpired(cmd=command, timeout=60)


def make_executable(path: Path) -> Path:
    """Create an empty strata.cmd file at path and return it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"")
    return path


def install_executable(monkeypatch, tmp_path):
    """Point STRATA_DATA_DIR at a fake install that contains strata.cmd."""
    exe = make_executable(tmp_path / "terminal" / "current" / "bin" / "strata.cmd")
    monkeypatch.setenv("STRATA_DATA_DIR", str(tmp_path))
    return exe


def make_model_folder(root: Path, relative: str) -> Path:
    """Create a split GGUF model folder with the two parts Strata expects."""
    folder = root / relative
    folder.mkdir(parents=True)
    (folder / "M-00001-of-00002.gguf").write_bytes(b"first part")
    (folder / "M-00002-of-00002.gguf").write_bytes(b"second part")
    return folder


# --- strata_exe -----------------------------------------------------------

def test_exe_is_found_under_strata_data_dir(tmp_path, monkeypatch):
    exe = install_executable(monkeypatch, tmp_path)

    assert strata.strata_exe() == exe


def test_exe_is_none_when_nothing_exists(tmp_path, monkeypatch):
    monkeypatch.delenv("STRATA_DATA_DIR", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(strata.shutil, "which", lambda name: None)

    assert strata.strata_exe() is None


# --- list_models ----------------------------------------------------------

def test_list_models_is_empty_without_exe(tmp_path, monkeypatch):
    models = tmp_path / "models"
    make_model_folder(models, "A/B")
    monkeypatch.delenv("STRATA_DATA_DIR", raising=False)
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.setattr(strata.shutil, "which", lambda name: None)
    monkeypatch.setenv("FOREMANKIT_STRATA_MODELS", str(models))

    assert strata.list_models() == []


def test_list_models_is_empty_without_models_root(tmp_path, monkeypatch):
    install_executable(monkeypatch, tmp_path)
    monkeypatch.delenv("FOREMANKIT_STRATA_MODELS", raising=False)

    assert strata.list_models() == []


def test_list_models_reports_a_split_model_folder(tmp_path, monkeypatch):
    install_executable(monkeypatch, tmp_path)
    models = tmp_path / "models"
    make_model_folder(models, "A/B")
    monkeypatch.setenv("FOREMANKIT_STRATA_MODELS", str(models))

    entries = strata.list_models()

    assert len(entries) == 1
    assert entries[0]["file"] == "strata:A/B"
    assert entries[0]["engine"] == "strata"
    assert entries[0]["fits"] is True


# --- resolve_folder -------------------------------------------------------

def test_resolve_folder_rejects_a_parent_traversal(tmp_path, monkeypatch):
    install_executable(monkeypatch, tmp_path)
    models = tmp_path / "models"
    make_model_folder(models, "A/B")
    monkeypatch.setenv("FOREMANKIT_STRATA_MODELS", str(models))

    with pytest.raises(ValueError):
        strata.resolve_folder("strata:../evil")


def test_resolve_folder_rejects_an_unknown_folder(tmp_path, monkeypatch):
    install_executable(monkeypatch, tmp_path)
    models = tmp_path / "models"
    make_model_folder(models, "A/B")
    monkeypatch.setenv("FOREMANKIT_STRATA_MODELS", str(models))

    with pytest.raises(ValueError):
        strata.resolve_folder("strata:A/missing")


def test_resolve_folder_accepts_a_known_folder(tmp_path, monkeypatch):
    install_executable(monkeypatch, tmp_path)
    models = tmp_path / "models"
    folder = make_model_folder(models, "A/B")
    monkeypatch.setenv("FOREMANKIT_STRATA_MODELS", str(models))

    assert strata.resolve_folder("strata:A/B") == folder.resolve()


# --- launch_command -------------------------------------------------------

def test_launch_command_is_local_by_default(tmp_path):
    command = strata.launch_command(tmp_path / "strata.cmd", tmp_path / "model", share=False)

    assert command[command.index("--access") + 1] == "local"
    assert "--api-key-env" not in command


def test_launch_command_exposes_the_lab_key_when_shared(tmp_path):
    command = strata.launch_command(tmp_path / "strata.cmd", tmp_path / "model", share=True)

    assert command[command.index("--access") + 1] == "lan"
    assert command[command.index("--api-key-env") + 1] == "FOREMANKIT_LAB_KEY"


# --- start ----------------------------------------------------------------

def test_start_fails_without_exe(tmp_path, monkeypatch):
    monkeypatch.delenv("STRATA_DATA_DIR", raising=False)
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.setattr(strata.shutil, "which", lambda name: None)

    with pytest.raises(ValueError):
        strata.start("strata:A/B")


def test_start_fails_when_share_has_no_lab_key(tmp_path, monkeypatch):
    install_executable(monkeypatch, tmp_path)
    models = tmp_path / "models"
    make_model_folder(models, "A/B")
    monkeypatch.setenv("FOREMANKIT_STRATA_MODELS", str(models))

    with pytest.raises(ValueError):
        strata.start("strata:A/B", share=True)


def test_start_passes_the_lab_key_in_the_environment(tmp_path, monkeypatch):
    install_executable(monkeypatch, tmp_path)
    models = tmp_path / "models"
    make_model_folder(models, "A/B")
    monkeypatch.setenv("FOREMANKIT_STRATA_MODELS", str(models))
    monkeypatch.setattr(strata.tempfile, "gettempdir", lambda: str(tmp_path))
    fake = FakePopen()
    monkeypatch.setattr(strata.subprocess, "Popen", fake)

    strata.start("strata:A/B", share=True, lab_key="k")

    _, kwargs = fake.calls[0]
    assert kwargs["env"]["FOREMANKIT_LAB_KEY"] == "k"


def test_start_uses_the_context_from_the_environment(tmp_path, monkeypatch):
    install_executable(monkeypatch, tmp_path)
    models = tmp_path / "models"
    make_model_folder(models, "A/B")
    monkeypatch.setenv("FOREMANKIT_STRATA_MODELS", str(models))
    monkeypatch.setenv("FOREMANKIT_STRATA_CTX", "128k")
    monkeypatch.setattr(strata.tempfile, "gettempdir", lambda: str(tmp_path))
    fake = FakePopen()
    monkeypatch.setattr(strata.subprocess, "Popen", fake)

    strata.start("strata:A/B")

    command, _ = fake.calls[0]
    assert command[command.index("--context") + 1] == "128k"


# --- stop -----------------------------------------------------------------

def test_stop_says_not_installed_without_exe(monkeypatch):
    monkeypatch.delenv("STRATA_DATA_DIR", raising=False)
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.setattr(strata.shutil, "which", lambda name: None)

    assert strata.stop() == "Strata not installed"


def test_stop_runs_the_stop_command(tmp_path, monkeypatch):
    install_executable(monkeypatch, tmp_path)
    fake = FakeRun()
    monkeypatch.setattr(strata.subprocess, "run", fake)

    assert strata.stop() == "Strata stopped"
    assert "--stop" in fake.calls[0][0]


def test_stop_reports_a_timeout(tmp_path, monkeypatch):
    install_executable(monkeypatch, tmp_path)
    monkeypatch.setattr(strata.subprocess, "run", FakeRun(timeout=True))

    assert strata.stop() == "Strata stop timed out"
