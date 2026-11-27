"""Where a delegated check may run outside the project folder, and which bash runs it on Windows.

On Windows `bash` on PATH is often the WSL launcher, which cannot see Windows paths, so verify uses Git Bash;
extra check folders come from routing.yaml verify.extra_roots.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

GIT_BASH_ENV = "FOREMANKIT_GIT_BASH"
GIT_BASH_CANDIDATES = (
    "C:/Program Files/Git/bin/bash.exe",
    "C:/Program Files (x86)/Git/bin/bash.exe",
)
SHELL_NAMES = frozenset({"bash", "sh"})
GIT_EXE_DEPTH = 3                  # git.exe lives in <root>/cmd, <root>/bin or <root>/mingw64/bin


def _bash_next_to_git(git_path: str, exists: Callable[[str], bool]) -> str | None:
    """The first existing <root>/bin/bash.exe for the git root one to three folders above git.exe, or None."""
    for root in list(Path(git_path).parents)[:GIT_EXE_DEPTH]:
        candidate = str(root / "bin" / "bash.exe")
        if exists(candidate):
            return candidate
    return None


def git_bash(
    env: Mapping[str, str] | None = None,
    which: Callable[[str], str | None] = shutil.which,
    exists: Callable[[str], bool] = os.path.isfile,
) -> str | None:
    """Git for Windows' bash.exe: env FOREMANKIT_GIT_BASH, the usual install folders, then next to `git` on PATH; or None."""
    if env is None:
        env = os.environ
    override = env.get(GIT_BASH_ENV)
    if override and exists(override):
        return override
    for candidate in GIT_BASH_CANDIDATES:
        if exists(candidate):
            return candidate
    git_path = which("git")
    if git_path is None:
        return None
    return _bash_next_to_git(git_path, exists)


def windows_shell(
    program: str,
    is_windows: bool | None = None,
    finder: Callable[[], str | None] = git_bash,
) -> str | None:
    """For `bash`/`sh` on Windows the Git Bash path, or "" when it is not installed (the caller refuses rather than start
    WSL bash); None when the program is not a shell or the OS is not Windows."""
    if is_windows is None:
        is_windows = os.name == "nt"
    name = Path(program).name.lower().removesuffix(".exe")
    if name not in SHELL_NAMES or not is_windows:
        return None
    return finder() or ""


def extra_roots(routing: Mapping[str, Any]) -> list[Path]:
    """Return the resolved absolute folders listed under verify.extra_roots in routing."""
    verify = routing.get("verify") or {}
    raw_roots = verify.get("extra_roots") or []
    roots: list[Path] = []
    for entry in raw_roots:
        expanded = os.path.expandvars(os.path.expanduser(str(entry)))
        if not expanded or not os.path.isabs(expanded):
            continue
        roots.append(Path(expanded).resolve())
    return roots


def matching_root(folder: str, roots: list[Path]) -> Path | None:
    """Return the first root that contains folder, or None."""
    if not os.path.isabs(folder):
        return None
    path = Path(folder).resolve()
    for root in roots:
        if path == root or root in path.parents:
            return root
    return None
