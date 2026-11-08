# GUI contract (approved 2026-11-08; visual spec = docs/gui/mockup.html, rationale = docs/gui/rationale.md)

The new panel replaces the inline `PAGE` of vscode-extension/extension.js with static files in vscode-extension/media/ that
the host loads into the webview (CSP with nonce, `asWebviewUri`). Data flow stays as it is today: the host polls the Python
backend (`python -m foremankit.panel <cmd>`, JSON) and posts messages; the webview posts actions back. Read the CURRENT
extension.js (class Panel: push*/handle/run*) and foremankit/panel.py first: field names come from there, NOT from the mockup's sample data.

## Files (each is owned by ONE task; do not edit another task's file)
- media/panel.css      all styles; tokens map to `--vscode-*`; dark/light via VS Code theme; container queries: <560 px = side panel (top tab bar), >=560 px = wide layout (left nav, 2 columns)
- media/strings.pl.js  `FK_STRINGS` catalog (Polish primary) + `FK_PLURALS`; every user-visible string goes through `FK.t(key, ...args)`
- media/panel.js       core: `window.FK`, state, message listener, render, event delegation, helpers, header, tab bar, vitals bar (GPU + runner limits), toasts, keyboard (arrow keys on tabs)
- media/screen-overview.js, screen-agents.js, screen-nodes.js, screen-limits.js, screen-settings.js   one screen each
- extension.js (host): loader of the media files, new status-bar item, new `merge` message; old PAGE kept behind setting `foremankit.legacyPanel` (default false) until the old tests are retired

## window.FK API (defined in panel.js; screens only use it)
```
FK.state    { status, workers, live, delegations, agentRuns, gpu, firewall, models, pair, busy, ui:{tab,sub,open:{}} }   // last message payload per type
FK.t(key, ...args)   FK.plural(n, key)   FK.esc(text)   FK.ic(name, cls)   FK.pill(kind, icon, text)   FK.sw(id, checked, label)
FK.meter(pct, {label, kind})   FK.post(msg)   FK.render()   FK.toast(text, {undo})
FK.screens = { overview, agents, nodes, limits, settings }   // each: { render(state) -> HTML string, after(rootEl)? }
FK.actions = {}      // name -> (arg, el) => void ; screens register with Object.assign(FK.actions, {...})
```
Markup rules: all HTML is built by escaped template strings; interactive elements use `data-act="name" data-arg="value"`; core delegates clicks/changes
to `FK.actions[name]`. Every control has a visible label or aria-label; status = icon + word (never colour only); focus visible.
Core renders: header (title, project, state pill, refresh), tab bar (overview, agents, nodes, limits, settings with badges), sticky vitals bar
(GPU load meter + VRAM + per-runner remaining limit, visible on EVERY tab), then `FK.screens[ui.tab].render(state)`. Missing data -> empty/unknown state, never a crash.

## Host -> webview messages (existing, keep): status, workers, live, delegations, agentRuns, gpu, firewall, models, pairState, pairFound, busy
## Webview -> host messages (existing, keep): refresh, config, preset, pair, open, thinking, quick, terminal
New: `{type:'merge', branch, report}`: host shows a VS Code modal ("Scal <branch> do main?"), then runs `fk agent-merge ...` in the ForemanKit terminal
(agent-merge itself still asks; the GUI never pushes and never deletes a branch). `{type:'agentStart', kind:'plan'|'batch'|'autopilot'|'ask', args}`: opens the ForemanKit terminal with the command, nothing runs silently.

## Product decisions (defaults for the open questions)
single webview with tabs; GUI shows and STARTS agent work only via a visible terminal; merge needs the modal + the "read the diff" tick when REVIEW REQUIRED;
reject keeps the branch; status-bar item "Claude 5h% · week% · N to merge · Codex pause"; UI language pl (FOREMANKIT_LANG respected by the host, strings catalog extensible);
night-run control lives under Settings > "Rzadziej"; agy / Codex / opencode remaining limit is shown as "dziś N" + "limit nieznany" unless a pause is active (provider limits are not readable).

## Quality bar
No inline event handlers, no external resources, no `eval`; functions short; JS must pass `node --check`; each file has a 2-4 line header comment.

## Strings (amendment)
`strings.pl.js` holds ONLY shared strings (keys `common.*`, `tabs.*`, `vitals.*`, `state.*`) and plural rules. Each screen file registers its own
strings with `FK.addStrings({ 'overview.title': '...', ... })` (keys prefixed by the screen name) at load time, so screens never edit another file.
`FK.t(key, ...args)` substitutes `{0}`, `{1}`; an unknown key returns the key itself. panel.js defines `FK.addStrings`.
Load order: panel.css, strings.pl.js, panel.js (defines FK), screen-*.js, then `FK.start()`.
