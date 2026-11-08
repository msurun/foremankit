"""Render and manage global ForemanKit rules for CLI leads.

Shared vendor files retain user instructions outside our marked block.
"""

from pathlib import Path

BEGIN_MARKER = "<!-- foremankit-lead:begin -->"
END_MARKER = "<!-- foremankit-lead:end -->"
RULE_PATHS = {
    "codex": Path(".codex/AGENTS.md"),
    "opencode": Path(".config/opencode/AGENTS.md"),
    "agy": Path(".gemini/config/rules/foremankit-lead.md"),
}
VENDOR_GUIDANCE = {
    "codex": "Codex lead: use ForemanKit through MCP or the fk shell command.",
    "opencode": "opencode lead: use ForemanKit through MCP or the fk shell command.",
    "agy": "agy lead: use the fk shell command; no MCP registration is available.",
}
COMMON_RULES = """
Delegate by default; you may write code yourself when delegation is not worth it.
Keep integration, live debugging and decisions with the lead. Scope each worker
to one file or independent unit, give exact interfaces and check commands, and
run independent units in parallel. Read project AGENTS.md and coding conventions.

Use these shell commands from the project directory:
- fk agent-run --project . --task-file task.md --runner codex
- fk agent-ask --project . --task-file question.md --runner codex
- fk agent-plan --project . @goal.md --out tasks/export --planner codex
- fk agent-run-batch --project . --plan tasks/plan.yaml --report-out batch.json
Choose eligible runners explicitly; the lead and worker may use the same vendor.
Inspect diffs and run checks before accepting work. For security, data and shared
interfaces require review. The reviewer vendor must differ from the author vendor;
a different runner name alone is insufficient, and unknown vendors prove nothing.
Workers never merge or push. Only use agent-merge after lead review and checks.

Sensitivity: normal means public/synthetic data or a few anonymised rows;
internal includes process data and internal documents; private includes credentials,
personal data and trade secrets. Read the nearest .foremankit/sensitivity marker;
a missing or invalid marker counts as private. Never allow private data for any CLI lead
or worker. Codex and agy leads default to an internal ceiling, subject to
routing.yaml agent_run.<runner>.max_sensitivity. Worker eligibility still applies:
Codex internal work requires max_sensitivity: internal; agy follows provider policy;
opencode allows normal data only. Never bypass a sensitivity refusal.

Split oversized or cut-off tasks before retrying. Stop and diagnose a failed paid
call; obtain user agreement before authorizing extra cost. Read only the context
needed for the next decision and request short worker reports. Keep final reports
concise. Follow project checks, small functions and helpful specific exceptions;
do not reformat untouched code.
"""


def rules_path(vendor: str) -> Path:
    """Return the global rules path; reject unsupported vendors with ValueError."""
    if vendor not in RULE_PATHS:
        raise ValueError(f"Unsupported CLI lead {vendor!r}; choose codex, agy or opencode.")
    return Path.home() / RULE_PATHS[vendor]


def render(vendor: str) -> str:
    """Return vendor-specific lead instructions without changing any files."""
    rules_path(vendor)
    ceiling = "normal only" if vendor == "opencode" else "internal by default"
    return (
        f"# ForemanKit lead rules\n\n{VENDOR_GUIDANCE[vendor]}\n"
        f"This lead's sensitivity ceiling is {ceiling}; private is never allowed.\n"
        f"{COMMON_RULES}"
    )


def _read_rules(path: Path) -> str:
    """Read without newline translation so unrelated content survives byte for byte."""
    if not path.exists():
        return ""
    with path.open(encoding="utf-8", newline="") as source:
        return source.read()


def _block_bounds(content: str) -> tuple[int, int] | None:
    """Locate one complete block or refuse ambiguous ownership markers."""
    if BEGIN_MARKER not in content and END_MARKER not in content:
        return None
    start = content.find(BEGIN_MARKER)
    end = content.find(END_MARKER)
    if content.count(BEGIN_MARKER) != 1 or content.count(END_MARKER) != 1 or end < start:
        raise ValueError("Invalid ForemanKit lead markers; repair the marked block before retrying.")
    end += len(END_MARKER)
    # The separating newline belongs to our block, preserving the original file ending.
    preceding = "\r\n" if content[max(0, start - 2):start] == "\r\n" else "\n"
    following = "\r\n" if content[end:end + 2] == "\r\n" else "\n"
    if content[:start].endswith(preceding):
        start -= len(preceding)
    if content[end:].startswith(following):
        end += len(following)
    return start, end


def _write_rules(path: Path, content: str) -> None:
    """Create parent directories and write without changing existing newline styles."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as destination:
        destination.write(content)


def install(vendor: str) -> Path:
    """Install or refresh owned rules, preserving other shared-file content."""
    path = rules_path(vendor)
    current = _read_rules(path)
    rendered = render(vendor)
    updated = rendered
    if vendor != "agy":
        block = f"\n{BEGIN_MARKER}\n{rendered}{END_MARKER}\n"
        bounds = _block_bounds(current)
        updated = current + block if bounds is None else (
            current[:bounds[0]] + block + current[bounds[1]:]
        )
    if current != updated:
        _write_rules(path, updated)
    return path


def uninstall(vendor: str) -> bool:
    """Remove our block or owned agy file; return whether anything was removed."""
    path = rules_path(vendor)
    if not path.exists():
        return False
    if vendor == "agy":
        path.unlink()
        return True
    current = _read_rules(path)
    bounds = _block_bounds(current)
    if bounds is None:
        return False
    _write_rules(path, current[:bounds[0]] + current[bounds[1]:])
    return True
