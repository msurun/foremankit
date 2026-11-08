// Shared webview state, navigation and accessible UI helpers for ForemanKit.
// Screens register through FK so host payloads and browser interaction stay in one place.
(() => {
  'use strict';
  const vscode = acquireVsCodeApi();
  const TAB_NAMES = ['overview', 'agents', 'nodes', 'limits', 'settings'];
  const TAB_ICONS = ['home', 'bot', 'nodes', 'chart', 'gear'];
  const RUNNER_NAMES = { agy: 'Antigravity', codex: 'Codex', opencode: 'opencode' };
  const MESSAGE_TYPES = ['status', 'workers', 'live', 'delegations', 'agentRuns',
    'gpu', 'firewall', 'models', 'project', 'lead'];
  const TOAST_DURATION_MS = 5000;
  const LEAD_PENDING_DURATION_MS = 8000; // Milliseconds allowed for the host to confirm a choice.
  const MIB_PER_GIB = 1024;
  const PERCENT_MAX = 100;
  const WARNING_PERCENT = 75;
  const ERROR_PERCENT = 90;
  const DIAGNOSTIC_THROTTLE_MS = 500; // Minimum milliseconds between identical messages.
  const diagnosticTimes = new Map();
  // Capture failures before initialization and clicks before action handlers change the UI.
  window.addEventListener('error', reportError, true);
  window.addEventListener('unhandledrejection', reportRejection, true);
  document.addEventListener('click', reportClick, true);
  const saved = vscode.getState() || {};
  const strings = Object.assign({
    'common.title': 'ForemanKit', 'common.refresh': 'Odśwież', 'common.undo': 'Cofnij',
    'common.unknown': 'Brak danych', 'common.projectUnknown': 'Projekt nieznany',
    'common.sections': 'Sekcje panelu', 'common.loading': 'Oczekiwanie na dane…',
    'tabs.overview': 'Przegląd', 'tabs.agents': 'Agenci', 'tabs.nodes': 'Węzły',
    'tabs.limits': 'Limity', 'tabs.settings': 'Ustawienia',
    'state.unknown': 'Stan nieznany', 'state.routerDown': 'Router nie działa',
    'state.ready': 'Router działa', 'state.busy': 'Trwa zmiana…',
    'state.attention': 'Sprawy wymagające uwagi: {0}',
    'vitals.label': 'Stan stały: GPU i limity wykonawców', 'vitals.gpu': 'GPU',
    'vitals.gpuLabel': 'Lokalny GPU', 'vitals.gpuLoad': 'Obciążenie GPU',
    'vitals.memoryReading': 'VRAM {0}/{1} GB',
    'vitals.gpuUnavailable': 'serwer lokalny wyłączony / brak GPU',
    'state.serverUp': 'Serwer działa', 'state.serverDown': 'Serwer nie działa',
    'state.serverStarting': 'Serwer się uruchamia', 'state.direct': 'Tryb bezpośredni',
    'state.delegationOn': 'Delegacja włączona', 'state.delegationOff': 'Delegacja wyłączona',
    'vitals.today': 'dziś {0}',
    'vitals.unknownLimit': 'limit nieznany', 'vitals.pause': 'pauza do {0}',
    'vitals.pauseSeconds': 'pauza: {0} s',
  }, window.FK_STRINGS || {});
  const plurals = Object.assign({}, window.FK_PLURALS || {});
  const state = { project: null, status: null, workers: null, live: null, delegations: null,
    agentRuns: null, gpu: null, firewall: null, models: null, lead: null, pair: {}, busy: false,
    ui: { tab: TAB_NAMES.includes(saved.ui?.tab) ? saved.ui.tab : 'overview',
      sub: saved.ui?.sub || 'batch', open: {} } };
  const drafts = new Map();
  let started = false;
  let renderedTab = null;
  let toastTimer = null;
  let undoAction = null;
  let highestLeadSequence = -Infinity;
  let latestLeadData = null;
  let leadPendingTimer = null;

  // Escape data before placing it in text or quoted HTML attributes.
  function esc(value) {
    const entities = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
    return String(value ?? '').replace(/[&<>"']/g, character => entities[character]);
  }

  // Substitute catalog placeholders without treating translated text as markup.
  function t(key, ...args) {
    return String(strings[key] ?? key).replace(/\{(\d+)\}/g,
      (placeholder, index) => String(args[Number(index)] ?? placeholder));
  }

  // Extend the catalog when a screen loads after the core.
  function addStrings(entries) {
    Object.assign(strings, entries);
  }

  // Use the catalog's Polish forms, with Intl selecting the grammatical category.
  function plural(count, key) {
    const forms = plurals[key];
    if (typeof forms === 'function') return forms(count);
    const category = new Intl.PluralRules('pl').select(count);
    const index = { one: 0, few: 1, many: 2, other: 2 }[category];
    const phrase = Array.isArray(forms) ? forms[index] : forms?.[category];
    return String(phrase ?? t(key, count)).replace(/\{0\}/g, String(count));
  }

  // Inline SVG keeps icons available under the webview's resource policy.
  function ic(name, className = '') {
    const paths = {
      check: 'm5 12 4 4L19 6', x: 'm6 6 12 12M18 6 6 18',
      refresh: 'M20 7v5h-5M4 17v-5h5M6 7a7 7 0 0 1 12-2l2 7M4 12l2 7a7 7 0 0 0 12-2',
      home: 'm3 11 9-8 9 8M5 10v11h14V10M10 21v-7h4v7',
      bot: 'M5 7h14v13H5zM12 3v4M8 12h1m6 0h1M9 16h6',
      nodes: 'M3 3h6v6H3zM15 15h6v6h-6zM15 3h6v6h-6zM6 9v9h9M9 6h6',
      chart: 'M4 3v18h17M8 17v-5m5 5V7m5 10V4',
      gear: 'M12 3v3m0 12v3M3 12h3m12 0h3M5 5l3 3m8 8 3 3M5 19l3-3M16 8l3-3M16 12a4 4 0 1 1-8 0 4 4 0 0 1 8 0',
      pause: 'M8 5v14M16 5v14', helmet: 'M4 15v-3a8 8 0 0 1 16 0v3M2 15h20v4H2zM12 3v8',
      dot: 'M12 10v4M10 12h4',
    };
    return `<svg class="ic ${esc(className)}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true"><path d="${paths[name] || paths.dot}"/></svg>`;
  }

  // Pair status words with icons so colour is never the only signal.
  function pill(kind, icon, text) {
    return `<span class="pill ${esc(kind)}">${ic(icon)}${esc(text)}</span>`;
  }

  // Switch IDs are also action arguments; screens decide what each switch changes.
  function sw(id, checked, label) {
    return `<button type="button" class="sw" id="${esc(id)}" role="switch" aria-checked="${Boolean(checked)}" aria-label="${esc(label)}" data-act="toggle" data-arg="${esc(id)}"><span aria-hidden="true"></span></button>`;
  }

  // Clamp percentages to protect meter layout from malformed host values.
  function meter(percent, options = {}) {
    const known = typeof percent === 'number' && Number.isFinite(percent);
    const value = known ? Math.max(0, Math.min(PERCENT_MAX, percent)) : 0;
    const kind = options.kind || (value >= ERROR_PERCENT ? 'err' : value >= WARNING_PERCENT ? 'warn' : '');
    const reading = known ? `aria-valuenow="${value}"` : `aria-valuetext="${esc(t('common.unknown'))}"`;
    return `<span class="meter" role="meter" aria-label="${esc(options.label || t('common.unknown'))}" aria-valuemin="0" aria-valuemax="100" ${reading}><span class="${esc(kind)}" style="width:${value}%"></span></span>`;
  }

  // Forward screen actions and diagnostics to the extension host.
  function post(message) {
    if (message.type === 'lead' && message.action === 'set') {
      state.leadPending = { vendor: message.vendor, until: Date.now() + LEAD_PENDING_DURATION_MS };
      state.lead = { ...latestLeadData, lead: message.vendor };
      clearTimeout(leadPendingTimer);
      leadPendingTimer = setTimeout(expireLeadPending, LEAD_PENDING_DURATION_MS);
    }
    vscode.postMessage(message);
  }

  // Expire old keys so repeated diagnostics cannot grow the cache indefinitely.
  function postDiagnostic(details) {
    const message = { type: 'diag', ...details };
    const key = JSON.stringify(message);
    const now = Date.now();
    for (const [previousKey, sentAt] of diagnosticTimes) {
      if (now - sentAt >= DIAGNOSTIC_THROTTLE_MS) diagnosticTimes.delete(previousKey);
    }
    if (diagnosticTimes.has(key)) return;
    diagnosticTimes.set(key, now);
    post(message);
  }

  // Omit directories, URL parameters and fragments from error source names.
  function sourceFileName(source) {
    return String(source || '').split(/[?#]/)[0].split(/[\\/]/).pop();
  }

  // Report browser failures without changing their default handling.
  function reportError(event) {
    postDiagnostic({ kind: 'error', message: String(event.message || 'Unknown error'),
      source: sourceFileName(event.filename), line: event.lineno || 0 });
  }

  // Rejections may contain an Error or a primitive instead of browser location fields.
  function reportRejection(event) {
    const reason = event.reason;
    postDiagnostic({ kind: 'error',
      message: String(reason?.message ?? reason ?? 'Unhandled rejection'),
      source: sourceFileName(reason?.fileName), line: reason?.lineNumber || 0 });
  }

  // Describe only action metadata or tag/class names; never read form values or text.
  function clickTarget(element) {
    if (element.hasAttribute('data-act')) {
      return `${element.tagName} data-act=${element.dataset.act} data-arg=${element.dataset.arg || ''}`;
    }
    return `${element.tagName}.${Array.from(element.classList).join('.')}`;
  }

  // Observe disabled actions too, without cancelling or dispatching the click.
  function reportClick(event) {
    const target = event.target?.closest ? event.target : event.target?.parentElement;
    if (!target) return;
    const element = target.closest('[data-act]') || target;
    postDiagnostic({ kind: 'click', target: clickTarget(element),
      disabled: Boolean(element.disabled), ariaDisabled: element.getAttribute('aria-disabled'),
      busy: !!state.busy, tab: state.ui.tab });
  }

  // Release the optimistic choice even if the host sends no further messages.
  function expireLeadPending() {
    if (!state.leadPending || Date.now() < state.leadPending.until) return;
    state.leadPending = null;
    state.lead = latestLeadData;
    render(true);
  }

  // Older hosts omit seq; numbered replies must never move the accepted sequence backwards.
  function acceptLead(data) {
    if (typeof data?.seq === 'number') {
      if (data.seq < highestLeadSequence) return false;
      highestLeadSequence = data.seq;
    }
    latestLeadData = data;
    const pending = state.leadPending;
    // Keep mismatched replies as host data, but show the choice until confirmed or expired.
    if (pending && (pending.vendor === data?.lead || Date.now() >= pending.until)) {
      state.leadPending = null;
      clearTimeout(leadPendingTimer);
    }
    state.lead = state.leadPending ? { ...data, lead: state.leadPending.vendor } : data;
    return true;
  }

  // Persist navigation independently of host data and transient form drafts.
  function persistNavigation() {
    vscode.setState({ ...vscode.getState(), ui: { tab: state.ui.tab, sub: state.ui.sub } });
  }

  // The backend queue contains branches still awaiting merge, regardless of review status.
  function agentAttentionCount(agentRuns) {
    const pauses = Object.values(agentRuns?.runners || {})
      .filter(runner => runner.paused_for_s > 0).length;
    const mergeQueue = Array.isArray(agentRuns?.merge_queue) ? agentRuns.merge_queue : [];
    return pauses + mergeQueue.length;
  }

  // Only an explicitly down router is an error; absent telemetry is unknown.
  function attentionCount() {
    return agentAttentionCount(state.agentRuns)
      + Number(state.status?.router?.up === false && !state.status?.direct_mode);
  }

  // Describe available subsystems without implying that all of them are healthy.
  function subsystemPill(status) {
    if (status?.server?.starting) return pill('info', 'refresh', t('state.serverStarting'));
    const isUp = status?.orchestrator?.up ?? status?.server?.up;
    if (typeof isUp === 'boolean') {
      return pill(isUp ? 'ok' : '', isUp ? 'check' : 'x',
        t(isUp ? 'state.serverUp' : 'state.serverDown'));
    }
    const switches = Object.values(status?.delegation || {});
    if (switches.some(value => typeof value === 'boolean')) {
      const isEnabled = switches.includes(true);
      return pill(isEnabled ? 'ok' : '', 'dot',
        t(isEnabled ? 'state.delegationOn' : 'state.delegationOff'));
    }
    return pill('', 'dot', t('state.unknown'));
  }

  // Router failures take priority over pauses and the remaining subsystem readings.
  function statusPill() {
    if (state.busy) return pill('info', 'refresh', t('state.busy'));
    const status = state.status;
    if (status?.router?.up === false && !status.direct_mode) {
      return pill('err', 'x', t('state.routerDown'));
    }
    if (attentionCount()) return pill('warn', 'pause', t('state.attention', attentionCount()));
    if (status?.direct_mode) return pill('info', 'dot', t('state.direct'));
    if (status?.router?.up === true) return pill('ok', 'check', t('state.ready'));
    return subsystemPill(status);
  }

  // Project identity comes from the host workspace rather than backend configuration.
  function header() {
    const projectName = state.project?.name || t('common.projectUnknown');
    return `<div class="app-head"><span class="title">${ic('helmet')}${esc(t('common.title'))}</span><span class="proj">${esc(projectName)}</span>${statusPill()}<span class="ago"><button class="iconbtn" data-act="refresh" aria-label="${esc(t('common.refresh'))}">${ic('refresh')}</button></span></div>`;
  }

  // Each tab has a stable ID for focus restoration and the ARIA panel relationship.
  function tabButton(name, index) {
    const selected = state.ui.tab === name;
    const count = name === 'overview' ? attentionCount() : name === 'agents'
      ? agentAttentionCount(state.agentRuns) : 0;
    const badge = count ? `<span class="cnt" aria-label="${esc(t('state.attention', count))}">${count}</span>` : '';
    return `<button class="tab" role="tab" id="tab-${name}" aria-selected="${selected}" aria-controls="panel" tabindex="${selected ? 0 : -1}" data-act="go" data-arg="${name}">${ic(TAB_ICONS[index])}<span class="l">${esc(t('tabs.' + name))}</span>${badge}</button>`;
  }

  // Render the same navigation in narrow and wide CSS layouts.
  function tabs() {
    return `<div class="tabs" role="tablist" aria-label="${esc(t('common.sections'))}">${TAB_NAMES.map(tabButton).join('')}</div>`;
  }

  // GPU memory arrives in MiB from nvidia-smi, not decimal gigabytes.
  function gpuVitals() {
    const gpu = state.gpu;
    if (!gpu) {
      return `<span class="vg" role="group" aria-label="${esc(t('vitals.gpuLabel'))}"><span>${esc(t('vitals.gpu'))}</span><span class="desc">${esc(t('vitals.gpuUnavailable'))}</span></span>`;
    }
    const load = Number.isFinite(gpu?.util) ? `${gpu.util}%` : t('common.unknown');
    const memory = Number.isFinite(gpu?.used) && Number.isFinite(gpu?.total)
      ? t('vitals.memoryReading', (gpu.used / MIB_PER_GIB).toLocaleString('pl', { maximumFractionDigits: 1 }),
        (gpu.total / MIB_PER_GIB).toLocaleString('pl', { maximumFractionDigits: 1 }))
      : t('common.unknown');
    return `<span class="vg" role="group" aria-label="${esc(t('vitals.gpuLabel'))}"><span>${esc(t('vitals.gpu'))}</span>${meter(gpu?.util, { label: t('vitals.gpuLoad') })}<b class="num">${esc(load)}</b><span class="num">${esc(memory)}</span></span>`;
  }

  // A provider pause is observable; provider remaining quota is not.
  function runnerPause(runner) {
    if (!(runner?.paused_for_s > 0)) return '';
    if (Number.isFinite(runner.retry_at) && runner.retry_at > 0) {
      const time = new Date(runner.retry_at * 1000).toLocaleTimeString('pl',
        { hour: '2-digit', minute: '2-digit' });
      return t('vitals.pause', time);
    }
    return t('vitals.pauseSeconds', Math.ceil(runner.paused_for_s));
  }

  // Show daily counts without mistaking configured daily caps for provider limits.
  function runnerVitals(name) {
    const runner = state.agentRuns?.runners?.[name];
    const label = runner?.label || RUNNER_NAMES[name];
    const today = t('vitals.today', runner?.today ?? runner?.runs_today ?? t('common.unknown'));
    const detail = [today, t('vitals.unknownLimit'), runnerPause(runner)].filter(Boolean).join(' · ');
    return `<button data-act="go" data-arg="limits" aria-label="${esc(label + ': ' + detail)}">${esc(label)} <em>${esc(detail)}</em></button>`;
  }

  // Keep vital health visible on every screen, matching the approved shell.
  function vitals() {
    return `<div class="vitals" aria-label="${esc(t('vitals.label'))}">${gpuVitals()}<span class="vr">${Object.keys(RUNNER_NAMES).map(runnerVitals).join('')}</span></div>`;
  }

  // Give the loader one stable shell rather than replacing the entire document.
  function ensureShell() {
    if (document.getElementById('panel')) return;
    const host = document.getElementById('fk-root') || document.body;
    const root = document.getElementById('app') || host.appendChild(document.createElement('div'));
    root.id = 'app';
    root.classList.add('app');
    root.innerHTML = '<div class="shell"><div class="top" id="fk-top"></div><main class="body" id="panel" role="tabpanel" tabindex="-1"></main></div><div class="toastwrap" id="fk-toast" aria-live="polite"></div>';
  }

  // Stable field names preserve unfinished edits when navigating away and back.
  function draftKey(element) {
    // A radio group shares one name and its state comes from the host: never restore it from a draft.
    if (element.type === 'radio') return null;
    const shared = element.name && element.dataset.arg ? `${element.name}:${element.dataset.arg}` : element.name;
    const identity = element.id || shared || element.dataset.arg;
    return identity ? `${state.ui.tab}:${identity}` : null;
  }

  // Store values, including unchecked controls, without storing host data in VS Code.
  function rememberDraft(element) {
    const key = draftKey(element);
    if (!key) return;
    drafts.set(key, { value: element.value, checked: element.checked });
  }

  // Reapply drafts after a screen's markup is created.
  function restoreDraft(element) {
    const draft = drafts.get(draftKey(element));
    if (!draft) return;
    if (element.type !== 'file') element.value = draft.value;
    if ('checked' in element) element.checked = draft.checked;
  }

  // Never replace a focused form during polling: cursor, composition and selection survive.
  function renderScreen(panel, force = false) {
    const editing = panel.contains(document.activeElement)
      && document.activeElement.matches('input, textarea, select, [contenteditable]');
    if (!force && editing && renderedTab === state.ui.tab) return;
    const screen = FK.screens[state.ui.tab];
    panel.innerHTML = screen ? screen.render(state) : `<p class="empty">${esc(t('common.loading'))}</p>`;
    panel.setAttribute('aria-labelledby', `tab-${state.ui.tab}`);
    panel.querySelectorAll('input, textarea, select').forEach(restoreDraft);
    if (screen?.after) screen.after(panel);
    renderedTab = state.ui.tab;
  }

  // Retain both container and document scroll when host polling refreshes the shell.
  function render(force = false) {
    ensureShell();
    persistNavigation();
    const root = document.getElementById('app');
    const panel = document.getElementById('panel');
    const focusId = document.activeElement?.id;
    const focusedRadio = document.activeElement?.type === 'radio' ? document.activeElement : null;
    const positions = [root.scrollTop, panel.scrollTop, window.scrollX, window.scrollY];
    document.getElementById('fk-top').innerHTML = header() + tabs() + vitals();
    renderScreen(panel, force);
    if (focusId && document.activeElement?.id !== focusId) {
      document.getElementById(focusId)?.focus({ preventScroll: true });
    }
    restoreRadioFocus(panel, focusedRadio);
    root.scrollTop = positions[0];
    panel.scrollTop = positions[1];
    window.scrollTo(positions[2], positions[3]);
  }

  // Lead radios have no IDs, so preserve their identity by group and action argument.
  function restoreRadioFocus(panel, previousRadio) {
    if (!previousRadio || panel.contains(previousRadio)) return;
    const replacement = Array.from(panel.querySelectorAll('input[type="radio"]')).find(
      radio => radio.name === previousRadio.name && radio.dataset.arg === previousRadio.dataset.arg);
    replacement?.focus({ preventScroll: true });
  }

  // Toasts update their own live region without disturbing form focus.
  function toast(text, options = {}) {
    ensureShell();
    clearTimeout(toastTimer);
    undoAction = options.undo || null;
    const button = undoAction ? `<button class="lnk" data-act="undo">${esc(t('common.undo'))}</button>` : '';
    document.getElementById('fk-toast').innerHTML = `<div class="toast"><span>${esc(text)}</span>${button}</div>`;
    toastTimer = setTimeout(clearToast, TOAST_DURATION_MS);
  }

  // Expired undo actions must not remain callable through stale controls.
  function clearToast() {
    document.getElementById('fk-toast').replaceChildren();
    undoAction = null;
  }

  // Navigation remains local; only explicit host actions cross the message bridge.
  function go(name) {
    if (!TAB_NAMES.includes(name)) return;
    state.ui.tab = name;
    render();
  }

  // Route native form changes once; checkbox clicks otherwise fire actions twice.
  function delegate(event) {
    const element = event.target.closest?.('[data-act]');
    if (!element || element.disabled || element.getAttribute('aria-disabled') === 'true') return;
    const isField = element.matches('input, select, textarea');
    if (event.type === 'click' && isField) return;
    const action = FK.actions[element.dataset.act];
    if (!action) return;
    action(element.dataset.arg, element);
    render();
  }

  // Accept only documented host message types, reconciling lead replies before rendering.
  function receive(event) {
    const message = event.data;
    if (!message || typeof message !== 'object') return;
    if (message.type === 'lead') {
      if (!acceptLead(message.data)) return;
    }
    else if (MESSAGE_TYPES.includes(message.type)) state[message.type] = message.data;
    else if (message.type === 'busy') state.busy = Boolean(message.value);
    else if (message.type === 'pairState') state.pair = { ...state.pair, state: message.data };
    else if (message.type === 'pairFound') state.pair = { ...state.pair, found: message.data };
    else return;
    // A focused input must not hide a lead update; render restores radio focus and scroll.
    render(message.type === 'lead');
  }

  // Follow the WAI-ARIA tab pattern for arrows, Home and End in either layout.
  function navigateTabs(event) {
    const tab = event.target.closest?.('[role="tab"].tab');
    if (!tab) return;
    const directions = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 };
    const current = TAB_NAMES.indexOf(tab.dataset.arg);
    let next = current;
    if (event.key in directions) next = (current + directions[event.key] + TAB_NAMES.length) % TAB_NAMES.length;
    else if (event.key === 'Home') next = 0;
    else if (event.key === 'End') next = TAB_NAMES.length - 1;
    else return;
    event.preventDefault();
    go(TAB_NAMES[next]);
    document.getElementById(`tab-${TAB_NAMES[next]}`).focus();
  }

  // Refresh deferred screen data after editing, without a focus loop on tab buttons.
  function refreshAfterEditing(event) {
    if (event.target.matches('input, textarea, select, [contenteditable]')) {
      setTimeout(render, 0);
    }
  }

  // Attach listeners once, after all screen scripts have registered their renderers.
  function start() {
    if (started) return;
    started = true;
    window.addEventListener('message', receive);
    document.addEventListener('click', delegate);
    document.addEventListener('change', delegate);
    document.addEventListener('keydown', navigateTabs);
    document.addEventListener('input', event => rememberDraft(event.target));
    document.addEventListener('change', event => rememberDraft(event.target));
    document.addEventListener('focusout', refreshAfterEditing);
    render();
    post({ type: 'refresh' });
  }

  const FK = { state, t, plural, esc, ic, pill, sw, meter, post, render, toast,
    addStrings, start, screens: {}, actions: {} };
  FK.actions.go = go;
  FK.actions.refresh = () => post({ type: 'refresh' });
  // An undo callback belongs to its screen; a string names a registered screen action.
  FK.actions.undo = () => {
    const action = undoAction;
    clearToast();
    if (typeof action === 'function') action();
    else if (typeof action === 'string') FK.actions[action]?.();
  };
  window.FK = FK;
})();
