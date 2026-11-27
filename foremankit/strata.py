"""Strata inference engine: finds strata.cmd and the split GGUF model folders.

Model folders live under FOREMANKIT_STRATA_MODELS; start() and stop() drive
the Strata launcher detached from the VS Code window.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

PREFIX = "strata:"
PORT = 8080
DEFAULT_CTX = "64k"
LOG_NAME = "strata.log"

def strata_exe() -> Path | None:
    """The strata.cmd of the Strata terminal: env STRATA_DATA_DIR/terminal/current/bin/strata.cmd, else env LOCALAPPDATA/Strata/terminal/current/bin/strata.cmd, else shutil.which("strata")."""
    candidates = []
    if "STRATA_DATA_DIR" in os.environ:
        candidates.append(Path(os.environ["STRATA_DATA_DIR"]) / "terminal" / "current" / "bin" / "strata.cmd")
    if "LOCALAPPDATA" in os.environ:
        candidates.append(Path(os.environ["LOCALAPPDATA"]) / "Strata" / "terminal" / "current" / "bin" / "strata.cmd")
    found = [path for path in candidates if path.exists()]
    if found:
        return found[0]
    path = shutil.which("strata")
    return Path(path) if path else None

def models_root() -> Path | None:
    """The Strata model folder: env FOREMANKIT_STRATA_MODELS when it is a directory, else None."""
    value = os.environ.get("FOREMANKIT_STRATA_MODELS")
    if not value or not Path(value).is_dir():
        return None
    return Path(value)

def model_folders(root: Path) -> list[Path]:
    """Unique parent folders of files matching *-00001-of-*.gguf found by root.rglob, at most 3 directory levels below root."""
    folders = set()
    for path in root.rglob("*-00001-of-*.gguf"):
        parts = path.relative_to(root).parts
        if len(parts) <= 4:
            folders.add(path.parent)
    return sorted(folders, key=lambda path: str(path).lower())

def is_strata_model(name: str) -> bool:
    """True when the name starts with PREFIX."""
    return name.startswith(PREFIX)

def list_models() -> list[dict]:
    """Every Strata model folder under FOREMANKIT_STRATA_MODELS: {"file", "engine", "size_gb", "tuned", "moe", "fits"}."""
    root = models_root()
    if root is None or strata_exe() is None:
        return []
    return [{"file": PREFIX + folder.relative_to(root).as_posix(), "engine": "strata", "size_gb": _folder_size(folder),
             "tuned": False, "moe": True, "fits": True} for folder in model_folders(root)]

def _folder_size(folder: Path) -> float:
    """The sum of *.gguf file sizes in the folder, in GiB."""
    return round(sum(path.stat().st_size for path in folder.glob("*.gguf")) / 2**30, 1)

def resolve_folder(name: str) -> Path:
    """The folder of a Strata model name (strata:folder/name); raises ValueError when the folder is not found."""
    root = models_root()
    if root is None:
        raise ValueError("FOREMANKIT_STRATA_MODELS is not set or not a directory")
    rest = name.removeprefix(PREFIX)
    candidate = (root / rest).resolve()
    if not candidate.is_relative_to(root.resolve()):
        raise ValueError(f"{name} is not inside {root}")
    if candidate not in [f.resolve() for f in model_folders(root)]:
        raise ValueError(f"{name} is not a Strata model folder")
    return candidate

def launch_command(exe: Path, folder: Path, share: bool, ctx: str = DEFAULT_CTX) -> list[str]:
    """The command to start Strata: ["strata", "launch", ...] with the model folder, context, access and port."""
    command = [str(exe), "launch", "--model-path", str(folder), "--context", ctx, "--kv", "q4_0", "--vision", "off",
               "--tune", "skip", "--access", "lan" if share else "local", "--port", str(PORT), "--no-tui", "--yes", "--restart"]
    if share:
        command.extend(["--api-key-env", "FOREMANKIT_LAB_KEY"])
    return command

def start(name: str, share: bool = False, lab_key: str | None = None) -> str:
    """Start Strata detached from VS Code: a terminal child dies when the window reloads (the router switch does that).
    The output goes to strata.log in the temp folder; --restart swaps a server that is already running."""
    exe = strata_exe()
    if exe is None:
        raise ValueError("Strata is not installed (strata.cmd not found; set STRATA_DATA_DIR)")
    folder = resolve_folder(name)
    ctx = os.getenv("FOREMANKIT_STRATA_CTX", DEFAULT_CTX)
    if share and not lab_key:
        raise ValueError("share requires a lab key")
    env = dict(os.environ)
    if share:
        env["FOREMANKIT_LAB_KEY"] = lab_key
    log = Path(tempfile.gettempdir()) / LOG_NAME
    with open(log, "w") as out:
        subprocess.Popen(launch_command(exe, folder, share, ctx), stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                         env=env, creationflags=getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
                         close_fds=True)
    return f"starting {name} on Strata (context {ctx}, log: {log}); loading takes about a minute"

def stop() -> str:
    """Stop Strata: return "Strata not installed" when strata_exe() is None, else "Strata stopped" or "Strata stop timed out"."""
    exe = strata_exe()
    if exe is None:
        return "Strata not installed"
    try:
        subprocess.run([str(exe), "launch", "--stop"], capture_output=True, text=True, check=False,
                       stdin=subprocess.DEVNULL, timeout=60)
        return "Strata stopped"
    except subprocess.TimeoutExpired:
        return "Strata stop timed out"
