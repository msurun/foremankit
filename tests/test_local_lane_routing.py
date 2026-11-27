"""The local lane inside the real chain walker and verify: local_first, a pinned node, lanes, extra roots, Git Bash.

No model is called: only the chain a task would walk and the folder/program checks are inspected.
"""
from pathlib import Path

import pytest

from foremankit import verify, verify_roots
from foremankit.chain import ChainRun
from foremankit.nodes import Node
from foremankit.records import RouterError, TaskRequest


def _pool(router, nodes):
    """Replace the router's node pool with `nodes`."""
    router.nodes = lambda: nodes


NODES = [Node(name="legion", is_self=True, accept="private"), Node(name="kaggle", accept="normal")]


def test_local_first_puts_the_pool_in_front_for_bulk_code(make_router, cfg):
    """bulk_code at normal starts on the local pool, the clouds follow in their order."""
    cfg["routing"]["chains"]["bulk_code"] = ["agy:flash_low", "llm", "groq"]
    chain = ChainRun(make_router(), TaskRequest("t", "bulk_code")).chain
    assert chain == ["llm", "agy:flash_low", "groq"]


def test_local_first_switch_off_keeps_the_chain(make_router, cfg):
    """local_lane.local_first: false restores the configured order."""
    cfg["routing"]["chains"]["bulk_code"] = ["agy:flash_low", "llm", "groq"]
    cfg["routing"]["local_lane"] = {"local_first": False}
    assert ChainRun(make_router(), TaskRequest("t", "bulk_code")).chain == ["agy:flash_low", "llm", "groq"]


def test_pinned_node_replaces_the_chain(make_router):
    """node="me" walks this machine only."""
    router = make_router()
    _pool(router, NODES)
    assert ChainRun(router, TaskRequest("t", "bulk_code", node="me")).chain == ["llm@legion"]


def test_pinned_node_refuses_data_above_its_level(make_router):
    """A node that accepts only normal data refuses an internal task before anything is sent."""
    router = make_router()
    _pool(router, NODES)
    with pytest.raises(RouterError, match="refused"):
        ChainRun(router, TaskRequest("t", "bulk_code", "internal", node="kaggle"))


def test_cloud_lane_drops_local_entries(make_router, cfg):
    """lane="cloud" (race mode) never reaches the pool."""
    cfg["routing"]["chains"]["quick"] = ["llm", "groq", "cerebras"]
    assert ChainRun(make_router(), TaskRequest("t", "quick", lane="cloud")).chain == ["groq", "cerebras"]


def test_private_chain_stays_local_whatever_the_lane_rules(make_router):
    """local_first never adds a cloud to a private task."""
    assert ChainRun(make_router(), TaskRequest("t", "quick", "private")).chain == ["llm"]


def test_check_folder_accepts_an_extra_root(tmp_path):
    """An absolute verify_cwd inside verify.extra_roots is accepted, one outside is refused."""
    project, extra = tmp_path / "project", tmp_path / "temp"
    (extra / "wt").mkdir(parents=True)
    project.mkdir()
    assert verify.check_folder(str(extra / "wt"), project, [extra.resolve()]) == (extra / "wt").resolve()
    with pytest.raises(verify.VerifyError, match="extra_roots"):
        verify.check_folder(str(extra / "wt"), project, [])


def test_check_folder_extra_root_keeps_protected_names(tmp_path):
    """.git inside an extra root is still refused."""
    (tmp_path / ".git").mkdir()
    with pytest.raises(verify.VerifyError, match="protected"):
        verify.check_folder(str(tmp_path / ".git"), tmp_path / "p", [tmp_path.resolve()])


def test_bash_runs_with_git_bash_on_windows(monkeypatch):
    """`bash` is started as Git Bash, never as the WSL launcher found on PATH."""
    monkeypatch.setattr(verify_roots, "windows_shell", lambda name: "C:/Git/bin/bash.exe" if name == "bash" else None)
    assert verify.resolve_executable("bash", Path(".")) == "C:/Git/bin/bash.exe"


def test_bash_without_git_bash_is_refused(monkeypatch):
    """No Git Bash: a clear refusal instead of a WSL error about missing paths."""
    monkeypatch.setattr(verify_roots, "windows_shell", lambda name: "")
    with pytest.raises(verify.VerifyError, match="Git Bash not found"):
        verify.resolve_executable("bash", Path("."))
