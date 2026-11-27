"""Tests for the verify_roots module.

Verifies logic for locating Git Bash on Windows, resolving extra project roots,
and matching folders to their parent roots.
"""

from pathlib import Path

from foremankit.verify_roots import (
    GIT_BASH_ENV,
    extra_roots,
    git_bash,
    matching_root,
    windows_shell,
)


def test_git_bash_uses_env_override_if_exists():
    """The FOREMANKIT_GIT_BASH environment variable is used if it points to an existing file."""
    env = {GIT_BASH_ENV: "C:/custom/bash.exe"}
    exists_map = {"C:/custom/bash.exe": True}

    def exists(path: str) -> bool:
        """Fake file check."""
        return exists_map.get(path, False)

    assert git_bash(env=env, exists=exists) == "C:/custom/bash.exe"


def test_git_bash_ignores_invalid_env_override():
    """The FOREMANKIT_GIT_BASH environment variable is ignored if the file does not exist."""
    env = {GIT_BASH_ENV: "C:/invalid/bash.exe"}
    # No candidates exist, no git exists
    assert git_bash(env=env, exists=lambda _: False, which=lambda _: None) is None


def test_git_bash_falls_back_to_standard_candidates():
    """Git Bash falls back to the hardcoded candidate paths if no env override is valid."""
    def exists(path: str) -> bool:
        """Fake file check."""
        return path == "C:/Program Files/Git/bin/bash.exe"

    assert git_bash(env={}, exists=exists) == "C:/Program Files/Git/bin/bash.exe"


def test_git_bash_derives_from_git_path():
    """Git Bash is found in the bin directory relative to the git executable location."""
    git_path = "C:/Git/cmd/git.exe"
    expected_bash = str(Path("C:/Git/bin/bash.exe"))

    def exists_with_no_candidates(path: str) -> bool:
        """Only the bash next to git exists."""
        return path == expected_bash

    assert git_bash(env={}, which=lambda _: git_path, exists=exists_with_no_candidates) == expected_bash


def test_git_bash_returns_none_when_nothing_found():
    """Git Bash returns None if no environment variable, candidate, or git path is valid."""
    assert git_bash(env={}, exists=lambda _: False, which=lambda _: None) is None


def test_windows_shell_returns_path_for_valid_shells():
    """windows_shell returns the finder path for bash and sh on Windows."""
    finder = lambda: "C:/bin/bash.exe"
    assert windows_shell("bash", is_windows=True, finder=finder) == "C:/bin/bash.exe"
    assert windows_shell("BASH.EXE", is_windows=True, finder=finder) == "C:/bin/bash.exe"
    assert windows_shell("sh", is_windows=True, finder=finder) == "C:/bin/bash.exe"


def test_windows_shell_returns_empty_string_if_finder_fails():
    """windows_shell returns an empty string if the shell is valid but finder returns None."""
    assert windows_shell("bash", is_windows=True, finder=lambda: None) == ""


def test_windows_shell_returns_none_for_invalid_inputs():
    """windows_shell returns None for non-shell programs or when not on Windows."""
    assert windows_shell("python", is_windows=True, finder=lambda: "bash.exe") is None
    assert windows_shell("bash", is_windows=False, finder=lambda: "bash.exe") is None


def test_extra_roots_resolves_valid_absolute_paths(tmp_path):
    """extra_roots extracts and resolves absolute paths from the routing configuration."""
    routing = {"verify": {"extra_roots": [str(tmp_path), "", "relative/dir"]}}
    assert extra_roots(routing) == [tmp_path.resolve()]


def test_extra_roots_returns_empty_for_empty_or_missing_config():
    """extra_roots returns an empty list if the configuration is missing or empty."""
    assert extra_roots({}) == []
    assert extra_roots({"verify": None}) == []
    assert extra_roots({"verify": {"extra_roots": []}}) == []


def test_extra_roots_expands_environment_variables(tmp_path, monkeypatch):
    """extra_roots expands environment variables within the root path strings."""
    monkeypatch.setenv("FK_TEST_ROOT", str(tmp_path))
    routing = {"verify": {"extra_roots": ["$FK_TEST_ROOT"]}}
    assert extra_roots(routing) == [tmp_path.resolve()]


def test_matching_root_finds_correct_parent(tmp_path):
    """matching_root returns the root if the folder is the root or a subfolder."""
    root = tmp_path.resolve()
    subfolder = root / "sub"
    subfolder.mkdir()

    assert matching_root(str(root), [root]) == root
    assert matching_root(str(subfolder), [root]) == root


def test_matching_root_returns_none_for_unrelated_or_relative_paths(tmp_path):
    """matching_root returns None if the folder is outside roots, relative, or escapes via .."""
    root = tmp_path.resolve()
    outside = tmp_path.parent.resolve() / "other"
    
    assert matching_root(str(outside), [root]) is None
    assert matching_root("relative/path", [root]) is None
    # "root/sub/../../outside" is an absolute path that resolves outside the root
    escaped_path = str(root / "sub" / ".." / ".." / "outside")
    assert matching_root(escaped_path, [root]) is None
