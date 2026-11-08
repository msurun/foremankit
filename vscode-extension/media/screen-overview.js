// Render the everyday overview using the backend's cached readings and counters.
// Keep actions on the documented FK bridge so this screen works in either panel layout.
(() => {
  'use strict';
  const FK = window.FK;
  const PERCENT_MAX = 100;
  const MILLISECONDS_PER_SECOND = 1000;
  const SECONDS_PER_MINUTE = 60;
  const RECENT_ITEMS = 8;
  const INBOX_VISIBLE_ITEMS = 6;
  const INBOX_URGENCY = { merge: 0, review: 1, pause: 2, config: 3 };
  const RUNNERS = ['codex', 'opencode', 'agy'];
  const REVIEW_SEVERITIES = ['high', 'medium', 'low'];
  FK.addStrings({
    'overview.usage': 'Limit Claude',
    'overview.session': 'Sesja 5 h',
    'overview.week': 'Tydzień',
    'overview.unknown': 'Brak danych',
    'overview.read': 'Odczytaj (~9 s)',
    'overview.mark': 'Ustaw znacznik',
    'overview.marker': 'Znacznik: {0}%',
    'overview.delta': '{0} pkt od znacznika',
    'overview.reset': 'Reset: {0}',
    'overview.age': 'Odczyt sprzed {0} min',
    'overview.readHelp': 'Odczyt uruchamia oficjalny klient Claude. Odczytuj przed i po dłuższej pracy.',
    'overview.noUsage': 'Brak odczytu limitu Claude',
    'overview.inbox': 'Czeka na Ciebie',
    'overview.emptyInbox': 'Brak zgłoszonych spraw',
    'overview.inboxHelp': 'Tu pojawią się gałęzie do przeglądu i scalenia, pauzy wykonawców i problemy konfiguracji.',
    'overview.needsMerge': '{0}: czeka na decyzję o scaleniu',
    'overview.reviewRequired': 'WYMAGA RECENZJI',
    'overview.inspect': 'Przejrzyj',
    'overview.verdict': 'Werdykt: {0}',
    'overview.high': 'Uwagi wysokiej wagi: {0}',
    'overview.medium': 'Uwagi średniej wagi: {0}',
    'overview.low': 'Uwagi niskiej wagi: {0}',
    'overview.branchGap': 'Lista gałęzi oczekujących na scalenie jest niedostępna.',
    'overview.review': 'Otwórz historię',
    'overview.branchReview': 'Nieudana recenzja modelu: {0}',
    'overview.reviewHelp': 'Otwórz historię i sprawdź przyczynę nieudanej recenzji przed ponowieniem. Stan gałęzi i scalenia nieznany.',
    'overview.mergedCount': ' · wpisy: {0}',
    'overview.showAll': 'Pokaż wszystkie',
    'overview.showLess': 'Pokaż mniej',
    'overview.pause': '{0}: pauza do {1}',
    'overview.pauseHelp': 'Próby po odmowie: {0}. Następny przebieg będzie próbą sondującą.',
    'overview.retry': 'Spróbuj teraz',
    'overview.fix': 'Napraw',
    'overview.settings': 'Ustawienia',
    'overview.switches': 'Przełączniki',
    'overview.delegation': 'Delegacja',
    'overview.agents': 'Przebiegi agentów',
    'overview.delegationHelp': 'Pomocnicy: płatne i darmowe chmury, modele lokalne, Antigravity.',
    'overview.agentsHelp': 'Agenci pracują w osobnych gałęziach git; Ty decydujesz o scaleniu.',
    'overview.on': 'Włączone',
    'overview.off': 'Wyłączone',
    'overview.ready': 'Gotowy',
    'overview.probing': 'Próba sondująca',
    'overview.runnerToday': 'dziś {0} · limit dostawcy nieznany',
    'overview.today': 'Dziś',
    'overview.calls': 'delegacji · {0}',
    'overview.equivalent': 'te same tokeny na Sonnet (szacunek)',
    'overview.runs': 'przebiegów agentów (dzień UTC)',
    'overview.passes': 'Zaliczone dziś: brak pełnego licznika',
    'overview.mergeRate': 'Czyste scalenia z ostatnich 7 dni: brak danych',
    'overview.activity': 'Ostatnia aktywność',
    'overview.history': 'historia',
    'overview.noActivity': 'Brak aktywności.',
    'overview.passed': 'Zaliczone',
    'overview.failed': 'Nieudane',
    'overview.changed': 'Wysłano zmianę ustawienia. Stan potwierdzi następne odświeżenie.',
    'overview.probeSent': 'Wysłano prośbę o zdjęcie pauzy. Następny przebieg będzie próbą sondującą.',
    'overview.error': 'Nie udało się pobrać danych: {0}',
    'overview.orchestrator': 'Orkiestrator',
    'overview.change': 'Zmień',
    'overview.agy': 'Antigravity',
    'overview.codex': 'Codex',
    'overview.opencode': 'opencode',
  });

  // Escape translated text as well: substitutions can contain backend output.
  function text(key, ...values) {
    return FK.esc(FK.t(`overview.${key}`, ...values));
  }

  // Keep every control on the core's delegated event path.
  function button(label, action, argument = '', style = 'sec sm') {
    return `<button class="btn ${style}" data-act="overview.${action}" `
      + `data-arg="${FK.esc(argument)}">${text(label)}</button>`;
  }

  // Match the approved section hierarchy and shared responsive classes.
  function section(title, content, wide = false) {
    return `<section class="sec${wide ? ' span2' : ''}">`
      + `<h3 class="sec-h">${text(title)}</h3>${content}</section>`;
  }

  // Missing percentages must never become a misleading zero-percent reading.
  function percentage(value) {
    return typeof value === 'number' && Number.isFinite(value)
      && value >= 0 && value <= PERCENT_MAX;
  }

  // Provider reset strings identify a window; a marker from an older window is invalid.
  function usageWindow(usage, prefix, label) {
    const reading = usage.last || {};
    const value = reading[`${prefix}_pct`];
    const baseline = usage.baseline || {};
    const delta = (usage.delta || {})[`${prefix}_pct`];
    const isSameWindow = reading[`${prefix}_resets`] === baseline[`${prefix}_resets`];
    const marker = isSameWindow && percentage(baseline[`${prefix}_pct`])
      ? `<i style="left:${baseline[`${prefix}_pct`]}%" title="`
        + `${text('marker', baseline[`${prefix}_pct`])}"></i>` : '';
    const meter = percentage(value) ? `<div class="meter" role="meter" aria-label="${text(label)}" `
      + `aria-valuemin="0" aria-valuemax="100" aria-valuenow="${value}">`
      + `<span style="width:${value}%"></span>${marker}</div>` : '';
    const reset = reading[`${prefix}_resets`];
    return `<div class="mrow"><div class="mtop"><span>${text(label)}</span>`
      + `<b class="num">${percentage(value) ? `${value}%` : text('unknown')}</b></div>${meter}`
      + `<div class="msub num">${reset ? text('reset', reset) : text('unknown')}`
      + ` · ${Number.isFinite(delta) ? text('delta', delta) : text('unknown')}</div></div>`;
  }

  // Render cached readings without starting an expensive refresh during rendering.
  function renderUsage(state) {
    const usage = state.agentRuns?.usage || {};
    const windows = usage.last ? `<div class="meters">${usageWindow(usage, 'session', 'session')}`
      + `${usageWindow(usage, 'week', 'week')}</div>` : `<b>${text('noUsage')}</b>`;
    const age = Number.isFinite(usage.age_s)
      ? text('age', Math.max(0, Math.round(usage.age_s / SECONDS_PER_MINUTE)))
      : text('unknown');
    return `<div class="box empty">${windows}<div class="btns"><span class="desc">${age}</span>`
      + `${button('read', 'read')}${usage.last ? button('mark', 'mark') : ''}</div>`
      + `<p class="fine">${text('readHelp')}</p></div>`;
  }

  // Unix timestamps in the bridge are seconds, whereas JavaScript dates use milliseconds.
  function clock(timestamp) {
    if (!Number.isFinite(timestamp) || timestamp <= 0) return FK.t('overview.unknown');
    return new Date(timestamp * MILLISECONDS_PER_SECOND).toLocaleString('pl-PL', {
      month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit',
    });
  }

  // Keep one clear action per inbox row.
  function inboxRow(item) {
    return `<li class="k-${item.kind}">${FK.ic(item.icon)}<span class="t">${item.title}${item.count > 1 ? text('mergedCount', item.count) : ''}</span>`
      + `<span class="s">${item.description}</span><span class="a">${item.action}</span></li>`;
  }

  // Attempts arrive newest first; a later successful review resolves older failures.
  function branchItems(state) {
    const attempts = (state.agentRuns?.model_reviews || []).filter((review) => review.branch);
    const items = attempts.map((review) => ({
      id: review.branch, status: review.status, kind: 'review', icon: 'x',
      title: text('branchReview', review.branch), description: text('reviewHelp'),
      action: button('review', 'agents', 'history'),
    }));
    return mergeInboxItems(items).filter((item) => item.status === 'failed');
  }

  // Owner verdicts and model findings are separate facts, not permission to merge.
  function mergeDescription(entry) {
    const counts = entry.counts_by_severity || {};
    const details = [FK.esc(entry.runner || FK.t('overview.unknown')),
      text('verdict', entry.verdict || FK.t('overview.unknown'))];
    if (entry.review_required) details.unshift(`<b>${text('reviewRequired')}</b>`);
    return details.concat(REVIEW_SEVERITIES.map((severity) =>
      text(severity, counts[severity] ?? FK.t('overview.unknown')))).join(' · ');
  }

  // Only the explicit queue establishes pending merges; the batch alone cannot.
  function mergeItems(state) {
    const queue = state.agentRuns?.merge_queue;
    if (!Array.isArray(queue)) return [];
    return queue.filter((entry) => entry?.branch).map((entry) => ({
      id: entry.branch, kind: 'merge', icon: entry.review_required ? 'eye' : 'merge',
      title: text('needsMerge', entry.id || entry.branch),
      description: `${FK.esc(entry.branch)} · ${mergeDescription(entry)}`,
      action: button('inspect', 'agents', 'batch', 'sm'),
    }));
  }

  // Kind separates unrelated problems that happen to share the same identifier.
  function mergeInboxItems(items) {
    const grouped = new Map();
    items.forEach((item) => {
      const key = JSON.stringify([item.kind, item.id]);
      const existing = grouped.get(key);
      if (existing) existing.count += item.count || 1;
      else grouped.set(key, { ...item, count: item.count || 1 });
    });
    return [...grouped.values()];
  }

  // Runner pause metadata is supplied directly by the quota tracker.
  function pauseItems(state) {
    return Object.entries(state.agentRuns?.runners || {})
      .filter(([, runner]) => runner.paused_for_s > 0)
      .map(([name, runner]) => ({
        id: name, kind: 'pause', icon: 'pause', title: text('pause', runner.label || name, clock(runner.retry_at)),
        description: text('pauseHelp', runner.strikes ?? FK.t('overview.unknown')),
        action: button('retry', 'retry', name),
      }));
  }

  // Only known backend repair instructions can produce a repair action.
  function canFix(instruction) {
    return typeof instruction === 'string' && (instruction.startsWith('apply-preset ')
      || instruction.startsWith('fix-model ') || instruction === 'download-llama');
  }

  // Unsupported repairs lead to settings instead of guessing command arguments.
  function configurationItems(state) {
    return (state.status?.preset?.issues || []).map((issue, index) => ({
      id: issue.id || issue.text || `unknown-${index}`,
      kind: 'config', icon: 'warn', title: FK.esc(issue.text || FK.t('overview.unknown')),
      description: '', action: canFix(issue.fix) ? button('fix', 'fix', issue.fix)
        : button('settings', 'settings'),
    }));
  }

  // Put explicit merge decisions ahead of review failures, pauses and repairs.
  function inboxItems(state) {
    return mergeInboxItems([
      ...mergeItems(state), ...branchItems(state), ...pauseItems(state), ...configurationItems(state),
    ]).sort((first, second) => INBOX_URGENCY[first.kind] - INBOX_URGENCY[second.kind]);
  }

  // Preserve expansion across polling renders using the documented screen UI state.
  function renderInbox(state) {
    const items = inboxItems(state);
    const isExpanded = state.ui?.open?.overviewInbox === true;
    const visible = isExpanded ? items : items.slice(0, INBOX_VISIBLE_ITEMS);
    const content = items.length ? `<ul class="inbox box">${visible.map(inboxRow).join('')}</ul>`
      : `<div class="box empty"><b>${text('emptyInbox')}</b><span>${text('inboxHelp')}</span></div>`;
    const toggle = items.length > INBOX_VISIBLE_ITEMS
      ? `<button class="btn sec sm" data-act="overview.inbox" aria-expanded="${isExpanded}">`
        + `${text(isExpanded ? 'showLess' : 'showAll')}</button>` : '';
    const gap = Array.isArray(state.agentRuns?.merge_queue)
      ? '' : `<p class="fine">${text('branchGap')}</p>`;
    return content + toggle + gap;
  }

  // Expansion affects presentation only and never sends a backend command.
  function toggleInbox() {
    FK.state.ui.open.overviewInbox = !FK.state.ui.open.overviewInbox;
    FK.render();
  }

  // Use our own action names rather than depending on another screen's switch bindings.
  function masterSwitch(name, enabled, label) {
    const isKnown = typeof enabled === 'boolean';
    return `<button class="sw" role="switch" aria-checked="${enabled === true}" `
      + `aria-label="${text(label)}" data-act="overview.toggle" data-arg="${name}" `
      + `${isKnown ? '' : 'disabled'}><span class="knob"></span></button>`
      + `<span class="desc">${text(isKnown ? (enabled ? 'on' : 'off') : 'unknown')}</span>`;
  }

  // These states describe availability, never unreported in-flight slot occupancy.
  function runnerChip(name, runner) {
    if (!runner) return `<span class="chip">${text(name)} · ${text('unknown')}</span>`;
    let status = runner.active ? text('ready') : text('off');
    if (runner.probing) status = text('probing');
    if (runner.paused_for_s > 0) status = text('pause', runner.label, clock(runner.retry_at));
    return `<button class="chip${runner.active ? '' : ' off'}" data-act="overview.agents" `
      + `data-arg="runners">${FK.ic(runner.paused_for_s > 0 ? 'pause' : 'dot')}`
      + `${FK.esc(runner.label || name)} · ${status} · `
      + `${text('runnerToday', runner.today ?? FK.t('overview.unknown'))}</button>`;
  }

  // The delegation master is the union of the four real source switches.
  function delegationEnabled(state) {
    const delegation = state.status?.delegation;
    if (!delegation) return undefined;
    return ['paid', 'free', 'local', 'agy'].some((name) => delegation[name] === true);
  }

  // Master switches retain server authority; refresh supplies the confirmed state.
  function renderSwitches(state) {
    const runners = state.agentRuns?.runners || {};
    return `<div class="box"><div class="swrow"><span class="lbl">${text('delegation')}</span>`
      + `${masterSwitch('delegation', delegationEnabled(state), 'delegation')}`
      + `<p class="desc">${text('delegationHelp')}</p></div><div class="swrow">`
      + `<span class="lbl">${text('agents')}</span>`
      + `${masterSwitch('agents', state.agentRuns?.enabled, 'agents')}`
      + `<p class="desc">${text('agentsHelp')}</p><div class="extra chips">`
      + `${RUNNERS.map((name) => runnerChip(name, runners[name])).join('')}</div></div>`
      + `<div class="swrow"><span class="lbl">${text('orchestrator')}</span>`
      + `${button('change', 'settings')}<p class="desc">`
      + `${FK.esc(state.status?.preset?.current || FK.t('overview.unknown'))}</p></div></div>`;
  }

  // Unknown money stays unknown, including when the true value could be zero.
  function money(value) {
    return Number.isFinite(value) ? new Intl.NumberFormat('pl-PL', {
      style: 'currency', currency: 'USD', maximumFractionDigits: 4,
    }).format(value) : FK.t('overview.unknown');
  }

  // A partial runner payload cannot establish a complete daily count.
  function dailyRuns(state) {
    const runners = state.agentRuns?.runners || {};
    if (!RUNNERS.every((name) => Number.isFinite(runners[name]?.today))) {
      return FK.t('overview.unknown');
    }
    return RUNNERS.reduce((total, name) => total + runners[name].today, 0);
  }

  // Avoid extrapolating daily pass totals or weekly merge rates from a truncated recent list.
  function renderToday(state) {
    const today = state.delegations?.today || {};
    const equivalent = state.delegations?.claude_equivalent?.today?.['sonnet-5.5'];
    return `<div class="stats"><div class="stat"><b class="num">`
      + `${FK.esc(today.calls ?? FK.t('overview.unknown'))}</b>`
      + `<span>${text('calls', money(today.cost))}</span></div><div class="stat">`
      + `<b class="num">${FK.esc(money(equivalent))}</b><span>${text('equivalent')}</span></div>`
      + `<div class="stat"><b class="num">${FK.esc(dailyRuns(state))}</b>`
      + `<span>${text('runs')}</span></div></div><p class="fine">${text('passes')}</p>`
      + `<p class="fine">${text('mergeRate')}</p>`;
  }

  // Normalize the two real activity shapes before sorting them together.
  function activityEntries(state) {
    const agents = (state.agentRuns?.recent || []).map((entry) => ({
      timestamp: entry.ts, label: [entry.id, entry.runner, entry.model].filter(Boolean).join(' · '),
      passed: entry.passed,
    }));
    const delegations = (state.delegations?.recent || []).map((entry) => ({
      timestamp: entry.ts, label: [entry.kind, entry.target].filter(Boolean).join(' · '),
      passed: entry.ok,
    }));
    return [...agents, ...delegations].sort((first, second) =>
      (second.timestamp || 0) - (first.timestamp || 0)).slice(0, RECENT_ITEMS);
  }

  // Render outcome words alongside icons so colour is never the only signal.
  function activityRow(entry) {
    return `<li><time>${FK.esc(clock(entry.timestamp))}</time>`
      + `${FK.ic(entry.passed ? 'check' : 'x', entry.passed ? 'ok' : 'err')}`
      + `<span>${FK.esc(entry.label)} · ${text(entry.passed ? 'passed' : 'failed')}</span></li>`;
  }

  // Recent activity combines sources without inventing unreported merges.
  function renderActivity(state) {
    const entries = activityEntries(state);
    return `${button('history', 'agents', 'history')}` + (entries.length
      ? `<ul class="feed">${entries.map(activityRow).join('')}</ul>`
      : `<p class="desc">${text('noActivity')}</p>`);
  }

  // Surface transport errors while preserving useful cached sections.
  function renderErrors(state) {
    return [state.status, state.agentRuns, state.delegations].filter((payload) => payload?.error)
      .map((payload) => `<div class="banner err span2" role="alert">${FK.ic('warn')}`
        + `<span>${text('error', payload.error)}</span></div>`).join('');
  }

  // The shared shell owns the header, navigation and sticky vitals.
  function render(state) {
    return renderErrors(state) + section('usage', renderUsage(state))
      + section('inbox', renderInbox(state)) + section('switches', renderSwitches(state))
      + section('today', renderToday(state)) + section('activity', renderActivity(state), true);
  }

  // Navigation changes only documented UI state and never invokes another screen's actions.
  function navigate(tab, subsection) {
    FK.state.ui.tab = tab;
    if (subsection) FK.state.ui.sub = subsection;
    FK.render();
  }

  // Route only exact repair formats already supported by the host.
  function fix(instruction) {
    if (instruction.startsWith('apply-preset ')) {
      FK.post({ type: 'preset', name: instruction.slice('apply-preset '.length) });
    } else if (instruction.startsWith('fix-model ')) {
      const [, name, model] = instruction.split(' ');
      FK.post({ type: 'config', action: 'fixModel', name, model });
    } else if (instruction === 'download-llama') {
      FK.post({ type: 'terminal', action: 'download-llama', model: '' });
    } else navigate('settings');
  }

  // Restoring each source preserves mixed delegation settings after a master toggle.
  function restoreDelegation(sources) {
    ['paid', 'free', 'local', 'agy'].forEach((name) => {
      FK.post({ type: 'config', action: 'delegationSet', name, enabled: sources[name] });
    });
  }

  // Undo resends the previous confirmed setting, leaving the backend authoritative.
  function toggle(name) {
    const isDelegation = name === 'delegation';
    const previous = isDelegation ? delegationEnabled(FK.state) : FK.state.agentRuns?.enabled;
    if (typeof previous !== 'boolean') return;
    const sources = { ...FK.state.status?.delegation };
    const action = isDelegation ? 'delegationSet' : 'agentRunSet';
    FK.post({ type: 'config', action, name: 'all', enabled: !previous });
    FK.toast(FK.t('overview.changed'), {
      undo: () => isDelegation ? restoreDelegation(sources)
        : FK.post({ type: 'config', action, name: 'all', enabled: previous }),
    });
  }

  // Clearing a pause makes the next real run a probe; it does not itself start a task.
  function retry(name) {
    if (!RUNNERS.includes(name)) return;
    FK.post({ type: 'config', action: 'agentRunResume', name });
    FK.toast(FK.t('overview.probeSent'));
  }

  FK.screens.overview = { render };
  Object.assign(FK.actions, {
    'overview.inbox': toggleInbox,
    'overview.read': () => FK.post({ type: 'config', action: 'usageRefresh' }),
    'overview.mark': () => FK.post({ type: 'config', action: 'usageMark' }),
    'overview.agents': (subsection) => navigate('agents', subsection),
    'overview.settings': () => navigate('settings'),
    'overview.retry': retry,
    'overview.fix': fix,
    'overview.toggle': toggle,
  });
})();
