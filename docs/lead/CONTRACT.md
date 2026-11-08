# CLI orchestrators (leads): contract (owner decisions 2026-11-08)
A "lead" is the tool that orchestrates a session. Values: claude (default, subscription), external (router behind Claude Code), codex, agy, opencode.
CLI leads (codex/agy/opencode) are launched in the ForemanKit terminal; no API proxying, gateway/direct/role are NOT touched.
Owner decisions: Codex MAY lead on `internal` data; rules files are GLOBAL (per vendor); a CLI lead MAY write code itself (the rules still recommend delegating);
the same vendor may be lead and worker; all three CLIs in phase 1; `private` data is never allowed for any lead; opencode only `normal`.
agy has no verified MCP format: its lead calls ForemanKit through the `fk` shell command (like Claude does today); MCP is registered only for codex and opencode (their `mcp add` CLIs exist).

## API (other tasks rely on these names exactly)
foremankit/lead_rules.py
  rules_path(vendor) -> Path      codex: ~/.codex/AGENTS.md (marked block inside), opencode: ~/.config/opencode/AGENTS.md (marked block), agy: ~/.gemini/config/rules/foremankit-lead.md (whole file owned by us)
  render(vendor) -> str           the rules text adapted from claude/CLAUDE.global.md and claude/foremankit-reference.md: no Claude-specific agents/subagents/hooks; delegate with `fk agent-run|agent-ask|agent-plan|agent-run-batch --project .`; sensitivity ceilings; reviewer vendor != author vendor; "you may write code yourself when delegation is not worth it"
  install(vendor) -> Path         idempotent; keeps other content of a shared file; marker lines <!-- foremankit-lead:begin --> / <!-- foremankit-lead:end -->
  uninstall(vendor) -> bool       removes only our block/file
foremankit/lead.py
  VENDORS = ("claude", "external", "codex", "agy", "opencode")
  ceiling(vendor) -> str          'internal' for codex/agy (routing.yaml agent_run.<runner>.max_sensitivity, default internal), 'normal' for opencode, 'private' for claude/external (they are governed elsewhere)
  get_lead() -> str / set_lead(vendor)   persisted in <state_dir>/lead.json {"vendor": ...}; unknown value -> 'claude'
  plan_launch(vendor, cwd) -> dict   {ok, command (list), cwd, env (dict incl. FOREMANKIT_LEAD=<vendor>), reason}: refuses with a clear reason when the repo sensitivity (upstream.repo_sensitivity; a missing .foremankit/sensitivity file counts as private) is above ceiling(vendor), when the vendor is claude/external (not a CLI lead), or when its binary is not found (reuse the binary lookup of agent_runner / providers)
  register_mcp(vendor) -> dict    {ok, message}: codex via `codex mcp add foremankit -- <foremankit-mcp command>` and opencode via `opencode mcp add --global foremankit --env FOREMANKIT_LEAD=<vendor> -- <command>`; agy: ok=False message 'agy uses the fk shell command'. Never raises on a missing binary.
