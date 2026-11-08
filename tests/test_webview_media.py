# Syntax gate for the new panel's static webview files (vscode-extension/media/*.js): a broken script blanks the panel.
# `node --check` parses each file; the same files must not use eval or inline handlers (CSP).
import shutil
import subprocess
from pathlib import Path

import pytest

MEDIA = Path(__file__).resolve().parents[1] / "vscode-extension" / "media"
SCRIPTS = sorted(MEDIA.glob("*.js"))
NEEDS_NODE = pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is not installed")


@NEEDS_NODE
@pytest.mark.parametrize("script", SCRIPTS, ids=lambda path: path.name)
def test_media_script_parses(script: Path) -> None:
    """Every media script is valid JavaScript."""
    done = subprocess.run(["node", "--check", str(script)], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda path: path.name)
def test_media_script_has_no_eval_or_inline_handlers(script: Path) -> None:
    """CSP forbids eval and inline on* handlers; the core delegates events by data-act."""
    text = script.read_text(encoding="utf-8")
    assert "eval(" not in text and "new Function(" not in text
    assert not any(f' on{name}=' in text for name in ("click", "change", "input", "keydown"))


def test_expected_media_files_exist_when_gui_is_built() -> None:
    """Once panel.js exists, all files named in docs/gui/CONTRACT.md must exist too."""
    if not (MEDIA / "panel.js").exists():
        pytest.skip("GUI not built yet")
    expected = ["panel.css", "strings.pl.js"] + [f"screen-{n}.js" for n in
                                                  ("overview", "agents", "nodes", "limits", "settings")]
    assert [n for n in expected if not (MEDIA / n).exists()] == []
