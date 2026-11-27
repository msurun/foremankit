"""Tests for parsing and loading local-queue task files.

Covers front-matter splitting, header validation, context coercion, digest
generation, and directory loading via `foremankit/local_queue_tasks.py`.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from foremankit.local_queue_tasks import (
    TaskFileError,
    load_tasks,
    parse_task,
)


def write(tmp_path: Path, name: str, text: str) -> Path:
    """Create a file in tmp_path with the given name and content, return its path."""
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


FULL_FILE = ("---\ntarget: foremankit/x.py\ncontext: [a.py, b.py]\nverify: python -m pytest tests/test_x.py -q\n"
             "verify_cwd: sub\nkind: quick\nsensitivity: internal\nnode: elitedesk\n---\nWrite x.\n")


def test_parse_task_full_header(tmp_path: Path) -> None:
    """A task file with all optional keys parses into the expected QueueTask."""
    task = parse_task(write(tmp_path, "one.md", FULL_FILE))
    assert task.name == "one"
    assert task.target == "foremankit/x.py"
    assert task.context == ("a.py", "b.py")
    assert task.verify == "python -m pytest tests/test_x.py -q"
    assert task.verify_cwd == "sub"
    assert task.kind == "quick"
    assert task.sensitivity == "internal"
    assert task.node == "elitedesk"
    assert task.task == "Write x."
    assert len(task.digest) == 16
    assert all(char in "0123456789abcdef" for char in task.digest)


def test_parse_task_defaults(
    tmp_path: Path,
) -> None:
    """A task file with only target and body fills in the default values."""
    content = "---\ntarget: a.py\n---\nDo it.\n"
    path = write(tmp_path, "minimal.md", content)

    task = parse_task(path)

    assert task.kind == "bulk_code"
    assert task.sensitivity == "normal"
    assert task.context == ()
    assert task.verify == ""
    assert task.verify_cwd == ""
    assert task.node == ""
    assert task.task == "Do it."


def test_parse_task_context_single_string(
    tmp_path: Path,
) -> None:
    """A context given as a plain string becomes a one-element tuple."""
    content = "---\ntarget: a.py\ncontext: one.py\n---\nBody.\n"
    path = write(tmp_path, "single.md", content)

    task = parse_task(path)

    assert task.context == ("one.py",)


def test_parse_task_accepts_bom(
    tmp_path: Path,
) -> None:
    """A BOM before the first '---' line does not prevent parsing."""
    content = "\ufeff---\ntarget: a.py\n---\nBody.\n"
    path = write(tmp_path, "bom.md", content)

    task = parse_task(path)

    assert task.target == "a.py"
    assert task.task == "Body."


@pytest.mark.parametrize(
    "body, expected_error_part",
    [
        ("no header\n", "missing the '---' header"),
        ("---\ntarget: a.py\nbody without end\n", "the header is not closed with '---'"),
        ("---\n- a\n---\nx\n", "the header must be a YAML mapping"),
        ("---\ntarget: a.py\ncolour: red\n---\nx\n", "unknown header keys: colour"),
        ("---\ntarget: a.py\nkind: poetry\n---\nx\n", "kind must be one of"),
        ("---\ntarget: a.py\nsensitivity: secret\n---\nx\n", "sensitivity must be one of"),
        ("---\nkind: quick\n---\nx\n", "target must be a non-empty string"),
        ("---\ntarget: C:/abs/a.py\n---\nx\n", "target must be a relative path"),
        ("---\ntarget: ../a.py\n---\nx\n", "target must be a relative path"),
        ("---\ntarget: a.py\n---\n\n", "the task text is empty"),
    ],
)
def test_parse_task_errors(
    tmp_path: Path, body: str, expected_error_part: str
) -> None:
    """Verify parse_task raises TaskFileError with the expected message fragment."""
    path = write(tmp_path, "bad.md", body)

    with pytest.raises(TaskFileError) as excinfo:
        parse_task(path)

    assert str(excinfo.value).startswith("bad.md")
    assert expected_error_part in str(excinfo.value)


def test_digest_changes_with_content(
    tmp_path: Path,
) -> None:
    """The digest differs when the file content changes."""
    body_a = "---\ntarget: a.py\n---\nFirst.\n"
    body_b = "---\ntarget: a.py\n---\nSecond.\n"

    path_a = write(tmp_path, "first.md", body_a)
    path_b = write(tmp_path, "second.md", body_b)

    task_a = parse_task(path_a)
    task_b = parse_task(path_b)

    assert task_a.digest != task_b.digest


def test_load_tasks_sorted_and_filtered(
    tmp_path: Path,
) -> None:
    """load_tasks returns tasks sorted by name and skips hidden, underscore and non-md files."""
    write(tmp_path, "b.md", "---\ntarget: b.py\n---\nB.\n")
    write(tmp_path, "a.md", "---\ntarget: a.py\n---\nA.\n")
    write(tmp_path, "_report.md", "---\ntarget: r.py\n---\nR.\n")
    write(tmp_path, ".hidden.md", "---\ntarget: h.py\n---\nH.\n")
    write(tmp_path, "notes.txt", "not a task\n")
    sub = tmp_path / "sub"
    sub.mkdir()
    write(sub, "c.md", "---\ntarget: c.py\n---\nC.\n")

    tasks = load_tasks(tmp_path)

    assert [task.name for task in tasks] == ["a", "b"]


def test_load_tasks_missing_directory(
    tmp_path: Path,
) -> None:
    """load_tasks raises TaskFileError when the directory does not exist."""
    with pytest.raises(TaskFileError):
        load_tasks(tmp_path / "missing")
