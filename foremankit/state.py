"""Persist JSON state with serialized updates and atomic replacement.
Keep CLI and server changes from overwriting each other across processes.
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
import time
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .agent_lock import git_lock
from .config import state_dir

_LOCK = threading.Lock()


def utc_day(ts: float) -> str:
    """Convert a Unix timestamp to a UTC date string (YYYY-MM-DD)."""
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")


def utc_month(ts: float) -> str:
    """Convert a Unix timestamp to a UTC month string (YYYY-MM)."""
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m")


def state_lock_identity(path: Path) -> Path:
    """Return a stable lock identity distinct from repository plumbing locks."""
    resolved_name = os.path.normcase(str(path.resolve()))
    digest = hashlib.sha256(resolved_name.encode("utf-8")).hexdigest()
    # The helper truncates long paths, so put the full identity at the end.
    return Path(f"foremankit-state-{digest}")


def write_state(path: Path, data: dict[str, Any]) -> None:
    """Replace JSON atomically; remove temporary files even when persistence fails."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.",
            suffix=".tmp", delete=False,
        ) as file_handle:
            temporary_path = Path(file_handle.name)
            json.dump(data, file_handle, indent=1)
        # Windows requires the temporary handle to be closed before replacement.
        os.replace(temporary_path, path)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


class StateStore:
    """Read-modify-write on every change so CLI toggles are seen by a running server."""

    def __init__(self, path: Path | None = None):
        self.path = path or state_dir() / "state.json"

    def load(self) -> dict[str, Any]:
        """Load the state file, returning an empty dict if missing or invalid."""
        try:
            with self.path.open(encoding="utf-8") as file_handle:
                data = json.load(file_handle)
                return data if isinstance(data, dict) else {}
        except (FileNotFoundError, json.JSONDecodeError):
            return {}

    def _save(self, data: dict[str, Any]) -> None:
        """Atomically save data to the state file using a temporary file."""
        write_state(self.path, data)

    def update(self, fn: Callable[[dict[str, Any]], Any]) -> Any:
        """Atomically read, modify, and write the state using a provided function."""
        with git_lock(state_lock_identity(self.path)):
            data = self.load()
            result = fn(data)
            self._save(data)
            return result


class CallLog:
    """Append-only JSONL with call metadata (never prompt bodies unless enabled)."""

    def __init__(self, path: Path | None = None):
        self.path = path or state_dir() / "calls.jsonl"

    def write(self, record: dict[str, Any]) -> None:
        """Append a single JSON record to the log file with a timestamp."""
        record = {"ts": round(time.time(), 3), **record}
        with _LOCK:
            self._ensure_parent_directory_exists()
            self._append_json_line(record)

    def read(self) -> list[dict[str, Any]]:
        """Read all valid JSON lines from the log file."""
        if not self.path.is_file():
            return []
        return self._parse_valid_json_lines()

    def _ensure_parent_directory_exists(self) -> None:
        """Create the parent directory for the log file if it does not exist."""
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _append_json_line(self, record: dict[str, Any]) -> None:
        """Append a JSON-serialized record to the log file."""
        with self.path.open("a", encoding="utf-8") as file_handle:
            file_handle.write(json.dumps(record, ensure_ascii=False) + "\n")

    def _parse_valid_json_lines(self) -> list[dict[str, Any]]:
        """Parse all non-empty lines in the log file into a list of dicts."""
        with self.path.open(encoding="utf-8") as file_handle:
            return self._collect_valid_json_records(file_handle)

    def _collect_valid_json_records(self, file_handle: Any) -> list[dict[str, Any]]:
        """Collect valid JSON records from a file handle, skipping invalid lines."""
        rows = []
        for line in file_handle:
            stripped_line = line.strip()
            if stripped_line:
                record = self._parse_single_line(stripped_line)
                if record is not None:
                    rows.append(record)
        return rows

    def _parse_single_line(self, line: str) -> dict[str, Any] | None:
        """Parse a single line into a dict, returning None if invalid."""
        try:
            return json.loads(line)
        except json.JSONDecodeError:
            return None
