"""Task files of `foremankit local-queue`: markdown with a small YAML header
(between two `---` lines) and the task text below it.

Keys: target (required), context, verify, verify_cwd, kind, sensitivity, node.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

FENCE = "---"
KEYS = frozenset({
    "target", "context", "verify", "verify_cwd", "kind", "sensitivity", "node",
})
KINDS = (
    "bulk_code", "data_script", "hard_code",
    "long_context", "quick", "summarize",
)
SENSITIVITIES = ("normal", "internal", "private")

DEFAULT_KIND = "bulk_code"
DEFAULT_SENSITIVITY = "normal"


class TaskFileError(ValueError):
    """A task file cannot be used."""


@dataclass(frozen=True)
class QueueTask:
    """A parsed local-queue task."""

    name: str          # file stem
    target: str        # file the answer is written to, relative to verify_cwd (or the project)
    task: str          # the markdown body
    context: tuple[str, ...] = ()
    verify: str = ""
    verify_cwd: str = ""
    kind: str = DEFAULT_KIND
    sensitivity: str = DEFAULT_SENSITIVITY
    node: str = ""
    digest: str = ""   # sha256 of the file bytes, first 16 hex chars


def split_front_matter(text: str) -> tuple[dict[str, Any], str]:
    """Return the YAML header and the markdown body of a task file text."""
    lines = text.lstrip("\ufeff").splitlines()
    if not lines or lines[0].strip() != FENCE:
        raise TaskFileError("missing the '---' header")
    for i, line in enumerate(lines[1:], start=1):
        if line.strip() == FENCE:
            break
    else:
        raise TaskFileError("the header is not closed with '---'")
    header_lines = lines[1:i]
    body = "\n".join(lines[i + 1:]).strip()
    try:
        header = yaml.safe_load("\n".join(header_lines))
    except yaml.YAMLError as error:
        raise TaskFileError(f"bad YAML header: {error}") from error
    if header is None:
        return {}, body
    if not isinstance(header, dict):
        raise TaskFileError("the header must be a YAML mapping")
    return header, body


def _context(value: Any) -> tuple[str, ...]:
    """Coerce the `context` header value into a tuple of file paths."""
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    if isinstance(value, list) and all(
        isinstance(context_item, str) for context_item in value
    ):
        return tuple(value)
    raise TaskFileError("context must be a file or a list of files")


def _check_target(target: Any) -> str:
    """Validate `target` and return it stripped."""
    if not isinstance(target, str) or not target.strip():
        raise TaskFileError("target must be a non-empty string")
    path = Path(target)
    if path.anchor or ".." in path.parts:
        raise TaskFileError("target must be a relative path inside the project")
    return target.strip()


def _check_header(header: dict[str, Any]) -> None:
    """Validate keys, kind and sensitivity of the header."""
    unknown = set(header) - KEYS
    if unknown:
        raise TaskFileError(
            "unknown header keys: " + ", ".join(sorted(unknown))
        )
    kind = header.get("kind", DEFAULT_KIND)
    if kind not in KINDS:
        raise TaskFileError(f"kind must be one of {', '.join(KINDS)}")
    sensitivity = header.get("sensitivity", DEFAULT_SENSITIVITY)
    if sensitivity not in SENSITIVITIES:
        raise TaskFileError(
            f"sensitivity must be one of {', '.join(SENSITIVITIES)}"
        )


def parse_task(path: Path) -> QueueTask:
    """Parse one markdown task file into a QueueTask."""
    try:
        return _parse_task_inner(path)
    except TaskFileError as error:
        raise TaskFileError(f"{path.name}: {error}") from error


def _parse_task_inner(path: Path) -> QueueTask:
    data = path.read_bytes()
    header, body = split_front_matter(data.decode("utf-8"))
    _check_header(header)
    if not body:
        raise TaskFileError("the task text is empty")
    return QueueTask(
        name=path.stem,
        target=_check_target(header.get("target")),
        task=body,
        context=_context(header.get("context")),
        verify=str(header.get("verify") or "").strip(),
        verify_cwd=str(header.get("verify_cwd") or "").strip(),
        kind=header.get("kind", DEFAULT_KIND),
        sensitivity=header.get("sensitivity", DEFAULT_SENSITIVITY),
        node=str(header.get("node") or "").strip(),
        digest=hashlib.sha256(data).hexdigest()[:16],
    )


def load_tasks(directory: Path) -> list[QueueTask]:
    """Load all task files directly inside `directory`, sorted by name."""
    if not directory.is_dir():
        raise TaskFileError(f"task folder not found: {directory}")
    tasks: list[QueueTask] = []
    for path in sorted(directory.glob("*.md")):
        if path.name.startswith("_") or path.name.startswith("."):
            continue
        tasks.append(parse_task(path))
    return tasks
