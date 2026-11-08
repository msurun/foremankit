// Render agent work, runner controls, and review history using the panel contract.
// Keep terminal launches explicit and never infer batch or merge facts from run outcomes.
(() => {
    'use strict';
    const FK = window.FK;
    const RUNNERS = ['codex', 'opencode', 'agy'];
    const SECONDS_TO_MS = 1000;
    const PERCENT = 100;
    const COMMANDS = {plan: 'agent-plan', batch: 'agent-run-batch',
        autopilot: 'agent-autopilot', ask: 'agent-ask'};
    const draft = {kind: 'plan', goal: '', project: '.', output: '', plan: '',
        report: '', branch: '', runner: 'codex', sensitivity: 'normal',
        planOnly: false, reviewed: false, sheet: ''};

    FK.addStrings({
        'agents.batch': 'Bieżąca partia', 'agents.runners': 'Wykonawcy',
        'agents.new': 'Nowe zadanie', 'agents.history': 'Historia',
        'agents.batchTab': 'Partia', 'agents.newTab': 'Nowe', 'agents.title': 'Agenci',
        'agents.noBatch': 'Bieżąca partia jest nieznana',
        'agents.batchGap': 'Backend nie przesyła raportu partii ani statusów jej zadań. Ostatnie przebiegi nie określają stanu gałęzi.',
        'agents.master': 'Przebiegi agentów', 'agents.switchHelp': 'Wyłączenie blokuje nowe starty; trwające przebiegi kończą się normalnie.',
        'agents.codex': 'Codex', 'agents.opencode': 'opencode', 'agents.agy': 'Antigravity',
        'agents.unknown': 'Nieznane', 'agents.off': 'Wyłączony', 'agents.ready': 'Włączony',
        'agents.probing': 'Próba sondująca', 'agents.pause': 'Pauza do {0}',
        'agents.strikes': 'Odmowy dostawcy: {0}', 'agents.retry': 'Spróbuj teraz',
        'agents.today': 'dziś {0}', 'agents.limit': 'limit nieznany',
        'agents.slots': 'Sloty (pojemność)', 'agents.data': 'Dane do',
        'agents.slotGap': 'Liczba zajętych slotów jest nieznana.',
        'agents.plan': 'Plan i partia', 'agents.autopilot': 'Autopilot', 'agents.ask': 'Pytanie tylko do odczytu',
        'agents.goal': 'Cel lub @plik z celem', 'agents.project': 'Folder projektu',
        'agents.output': 'Folder planu / pracy autopilota', 'agents.planPath': 'Ścieżka do plan.yaml',
        'agents.report': 'Ścieżka do raportu JSON', 'agents.branch': 'Gałąź do scalenia',
        'agents.runner': 'Planista / wykonawca', 'agents.sensitivity': 'Poziom danych',
        'agents.normal': 'normal: kod i dane publiczne', 'agents.internal': 'internal: dane procesowe',
        'agents.private': 'private: niedostępne — dane zostają u prowadzącego',
        'agents.planOnly': 'Tylko plan — zatrzymaj przed przebiegami',
        'agents.startPlan': 'Przygotuj plan', 'agents.startBatch': 'Uruchom partię',
        'agents.startAuto': 'Uruchom autopilota', 'agents.startAsk': 'Zadaj pytanie',
        'agents.questionFile': 'Plik tekstowy z pytaniem',
        'agents.flowHelp': 'Cel → plan → przejrzyj plan.yaml i lead_items.md → uruchom partię → przegląd i scalanie.',
        'agents.terminalHelp': 'Każdy przycisk uruchamia polecenie w widocznym terminalu. Wynik sprawdź w terminalu i raporcie.',
        'agents.askHelp': 'Pytanie jest tylko do odczytu; zmiany plików są cofane.',
        'agents.autoHelp': 'Autopilot planuje, uruchamia i recenzuje; kończy raportem dla prowadzącego.',
        'agents.command': 'Polecenie w terminalu (argumenty jako JSON)',
        'agents.required': 'Uzupełnij wymagane ścieżki i cel. opencode obsługuje tylko dane normal.',
        'agents.planReview': 'Przejrzałem plan.yaml i lead_items.md',
        'agents.resume': 'Wznów partię z raportu',
        'agents.mergeOpen': 'Scal gałąź…', 'agents.mergeTitle': 'Scalić {0} do main?',
        'agents.merge': 'Scal {0} do main', 'agents.cancel': 'Anuluj',
        'agents.reviewRequired': 'WYMAGA RECENZJI', 'agents.readDiff': 'Przeczytałem diff',
        'agents.mergeGap': 'Nieznane: zmienione pliki, +/−, sprawdzenie i wymóg recenzji. Sprawdź diff i raport przed scaleniem.',
        'agents.mergeHelp': 'Zaznacz „Przeczytałem diff”, aby odblokować scalanie. Następnie host poprosi o potwierdzenie.',
        'agents.reject': 'Odrzuć…', 'agents.rejectTitle': 'Pozostawić gałąź bez scalenia?',
        'agents.keepBranch': 'Zostaw gałąź', 'agents.rejectHelp': 'Gałąź zostaje. API panelu nie udostępnia zapisu werdyktu odrzucenia.',
        'agents.clean': 'Czyste scalenia (bez poprawek / wszystkie werdykty)',
        'agents.rate': '{0}% · {1}/{2}', 'agents.reviewCounts': 'Po poprawce: {0} · odrzucone: {1} · blokery: {2}',
        'agents.models': 'Recenzje modeli', 'agents.recent': 'Ostatnie przebiegi',
        'agents.empty': 'Brak danych', 'agents.passed': 'Sprawdzenie zaliczone',
        'agents.failed': 'Sprawdzenie niezaliczone', 'agents.seconds': '{0} s',
        'agents.severity': 'Wysokie: {0} · średnie: {1} · niskie: {2}',
        'agents.reviewStatus': 'Status recenzji: {0}'
    });

    // Escape translated text too: substitutions may include backend or user input.
    function text(key, ...values) {
        return FK.esc(FK.t('agents.' + key, ...values));
    }

    // Keep action names local to this screen to avoid collisions with parallel screens.
    function button(action, label, argument = '', disabled = false) {
        return `<button class="btn sec sm" data-act="agents.${action}" data-arg="${FK.esc(argument)}"${disabled ? ' disabled' : ''}>${label}</button>`;
    }

    // Missing values remain distinguishable from valid zero counters.
    function valueOrUnknown(value) {
        return value === undefined || value === null || value === ''
            ? text('unknown') : FK.esc(String(value));
    }

    // Native checkboxes provide labels and delegated changes without inline handlers.
    function checkbox(field, label, checked) {
        return `<label class="check"><input type="checkbox" data-act="agents.field" data-arg="${field}"${checked ? ' checked' : ''}>${label}</label>`;
    }

    // Persist form values outside rendered markup so polling does not erase drafts.
    function input(field, label) {
        return `<label class="f">${text(label)}<input type="text" data-act="agents.field" data-arg="${field}" value="${FK.esc(draft[field])}"></label>`;
    }

    // Store actual switch state from the backend rather than guessing active defaults.
    function runnerSwitch(name, enabled) {
        return `<label class="check"><input type="checkbox" role="switch" data-act="agents.toggle" data-arg="${name}"${enabled ? ' checked' : ''}${typeof enabled !== 'boolean' ? ' disabled' : ''}>${text(name === 'all' ? 'master' : name)}</label>`;
    }

    // A pause timestamp is Unix seconds, while JavaScript clocks use milliseconds.
    function isPaused(runner) {
        return Number(runner.retry_at) * SECONDS_TO_MS > Date.now();
    }

    // A switch being on does not establish that the runner is currently idle.
    function runnerStatus(runner) {
        if (isPaused(runner)) {
            const until = new Date(runner.retry_at * SECONDS_TO_MS).toLocaleTimeString();
            return FK.pill('warn', 'pause', FK.t('agents.pause', until));
        }
        if (runner.probing) return FK.pill('info', 'refresh', FK.t('agents.probing'));
        if (typeof runner.active !== 'boolean') return FK.pill('mute', 'clock', FK.t('agents.unknown'));
        return FK.pill(runner.active ? 'ok' : 'mute', runner.active ? 'check' : 'x',
            FK.t('agents.' + (runner.active ? 'ready' : 'off')));
    }

    // Provider limits cannot be inferred from local daily-limit configuration.
    function runnerCard(name, runner) {
        const today = runner.runs_today ?? FK.t('agents.unknown');
        const data = typeof runner.internal_data === 'boolean'
            ? (runner.internal_data ? 'internal' : 'normal') : FK.t('agents.unknown');
        return `<div class="box rcard"><div class="rhead"><b>${text(name)}</b>
            ${runnerSwitch(name, runner.own)}<span class="desc mono">${valueOrUnknown(runner.model)}</span></div>
            <div class="rstate">${runnerStatus(runner)}${isPaused(runner) ? button('retry', text('retry'), name) : ''}</div>
            <p class="desc">${text('today', today)} · ${isPaused(runner) ? text('strikes', runner.strikes ?? '?') : text('limit')}</p>
            <dl class="kv"><div><dt>${text('slots')}</dt><dd>${valueOrUnknown(runner.slots)}</dd></div>
            <div><dt>${text('data')}</dt><dd>${FK.esc(data)}</dd></div></dl><p class="fine">${text('slotGap')}</p></div>`;
    }

    // Always display all three runners, including unknown entries during initial loading.
    function renderRunners(payload) {
        return `<div class="box swrow">${runnerSwitch('all', payload.enabled)}
            <p class="desc">${text('switchHelp')}</p></div><div class="cards">
            ${RUNNERS.map(name => runnerCard(name, (payload.runners || {})[name] || {})).join('')}</div>`;
    }

    // No batch rows exist in agentRuns; recent outcomes must never masquerade as report statuses.
    function renderBatch() {
        return `<div class="box empty"><b>${text('noBatch')}</b><p>${text('batchGap')}</p>
            ${button('sub', text('startPlan'), 'new')}</div><div class="box form">
            ${input('report', 'report')}${input('branch', 'branch')}<div class="btns">
            ${button('sheet', text('mergeOpen'), 'merge', !draft.branch || !draft.report)}
            ${button('sheet', text('reject'), 'reject', !draft.branch)}</div>${renderSheet()}</div>`;
    }

    // Unknown review requirements use the conservative diff acknowledgement gate.
    function renderSheet() {
        if (!draft.sheet) return '';
        if (draft.sheet === 'reject') return `<div class="sheet"><h4>${text('rejectTitle')}</h4>
            <p>${text('rejectHelp')}</p>${button('close', text('keepBranch'))}</div>`;
        return `<div class="sheet" role="group" aria-label="${text('mergeTitle', draft.branch)}">
            <h4>${text('mergeTitle', draft.branch)}</h4><p class="mono">${FK.esc(draft.branch)} → main</p>
            <p class="desc">${text('report')}: ${FK.esc(draft.report)}</p>
            <div class="banner warn">${FK.ic('shield')}${text('reviewRequired')}</div>
            <p>${text('mergeGap')}</p>${checkbox('reviewed', text('readDiff'), draft.reviewed)}
            <p class="fine">${text('mergeHelp')}</p><div class="btns">
            ${button('merge', text('merge', draft.branch), '', !draft.reviewed)}
            ${button('close', text('cancel'))}</div></div>`;
    }

    // Options have stable protocol values while their visible labels are translated.
    function select(field, choices) {
        return `<label class="f">${text(field)}<select data-act="agents.field" data-arg="${field}">
            ${choices.map(choice => `<option value="${choice}"${draft[field] === choice ? ' selected' : ''}>${text(choice)}</option>`).join('')}
            ${field === 'sensitivity' ? `<option disabled>${text('private')}</option>` : ''}</select></label>`;
    }

    // Build CLI argument arrays; the host owns terminal quoting and execution.
    function launchArguments(kind) {
        const project = ['--project', draft.project];
        if (kind === 'batch') return ['--plan', draft.plan, ...project,
            '--report-out', draft.report];
        if (kind === 'autopilot') return [draft.goal, ...project, '--work', draft.output,
            '--max-fix-rounds', '1', ...(draft.planOnly ? ['--plan-only'] : [])];
        const selection = ['--sensitivity', draft.sensitivity];
        if (kind === 'ask') return ['--task-file', draft.goal, ...project,
            '--runner', draft.runner, ...selection];
        return [draft.goal, ...project, '--out', draft.output,
            '--planner', draft.runner, ...selection];
    }

    // Validate only facts available locally; terminal output establishes completion.
    function canStart(kind) {
        if (!draft.project.trim()) return false;
        if (kind === 'batch') return !!draft.plan.trim() && !!draft.report.trim() && draft.planReviewed;
        if (!draft.goal.trim()) return false;
        if (kind !== 'autopilot' && draft.runner === 'opencode' && draft.sensitivity === 'internal') return false;
        return kind === 'ask' || !!draft.output.trim();
    }

    // The plan-to-batch transition requires a fresh explicit human acknowledgement.
    function batchControls() {
        return `${input('plan', 'planPath')}${input('report', 'report')}
            ${checkbox('planReviewed', text('planReview'), draft.planReviewed)}
            ${button('start', text('startBatch'), 'batch', !canStart('batch'))}
            ${button('resume', text('resume'), '', !canStart('batch'))}`;
    }

    // Show the exact argument vector without claiming that a requested plan has finished.
    function renderNew() {
        const kind = draft.kind;
        const labels = {plan: 'startPlan', autopilot: 'startAuto', ask: 'startAsk'};
        return `<div class="box form"><div class="pseg" role="group" aria-label="${text('new')}">
            ${['plan', 'autopilot', 'ask'].map(name => button('kind', text(name), name, kind === name)).join('')}</div>
            <p class="desc">${text(kind === 'plan' ? 'flowHelp' : kind === 'ask' ? 'askHelp' : 'autoHelp')}</p>
            ${input('goal', kind === 'ask' ? 'questionFile' : 'goal')}${input('project', 'project')}
            ${kind === 'ask' ? '' : input('output', 'output')}
            ${kind === 'autopilot' ? checkbox('planOnly', text('planOnly'), draft.planOnly)
                : select('runner', RUNNERS) + select('sensitivity', ['normal', 'internal'])}
            <p class="fine">${text('terminalHelp')}</p><details class="cmd"><summary>${text('command')}</summary>
            <code>fk ${COMMANDS[kind]} ${FK.esc(JSON.stringify(launchArguments(kind)))}</code></details>
            ${button('start', text(labels[kind]), kind, !canStart(kind))}
            ${kind === 'plan' ? batchControls() : ''}</div>`;
    }

    // clean_rate is merged / all verdicts, not the check-pass rate or a seven-day window.
    function reviewRate(entry) {
        const [name, review] = entry;
        const percent = Number.isFinite(review.clean_rate) ? Math.round(review.clean_rate * PERCENT) : null;
        const rate = percent === null ? text('unknown') : text('rate', percent, review.merged, review.reviews);
        return `<div class="rate"><b>${FK.esc(name)}</b><span>${rate}</span></div>
            <p class="fine">${text('reviewCounts', review.merged_after_fix, review.rejected, review.blockers)}</p>`;
    }

    // Retain every model-review attempt and its explicit backend status.
    function modelReview(review) {
        const counts = review.counts_by_severity || {};
        return `<li><b class="mono">${valueOrUnknown(review.branch)}</b> · ${valueOrUnknown(review.reviewer)}
            <p>${text('reviewStatus', review.status || FK.t('agents.unknown'))}</p>
            <p class="desc">${text('severity', counts.high ?? '?', counts.medium ?? '?', counts.low ?? '?')}</p></li>`;
    }

    // A passed check does not imply a merge or a completed human review.
    function recentRun(run) {
        const timestamp = Number(run.ts) > 0
            ? new Date(run.ts * SECONDS_TO_MS).toLocaleString() : FK.t('agents.unknown');
        const status = typeof run.passed === 'boolean'
            ? FK.pill(run.passed ? 'ok' : 'err', run.passed ? 'check' : 'x', FK.t('agents.' + (run.passed ? 'passed' : 'failed')))
            : FK.pill('mute', 'clock', FK.t('agents.unknown'));
        return `<li><time>${FK.esc(timestamp)}</time> <b>${valueOrUnknown(run.id)}</b> ${status}
            <p class="desc">${valueOrUnknown(run.runner)} · ${valueOrUnknown(run.model)} ·
            ${run.seconds == null ? text('unknown') : text('seconds', run.seconds)}</p></li>`;
    }

    // Empty sections remain visible so a missing history is never mistaken for success.
    function historyBox(title, content) {
        return `<div class="box rcard"><h4>${text(title)}</h4>${content || `<p class="desc">${text('empty')}</p>`}</div>`;
    }

    // Backend summaries are reused without inventing model, vendor, or findings fields.
    function renderHistory(payload) {
        const reviews = Object.entries(payload.reviews || {}).map(reviewRate).join('');
        const models = Array.isArray(payload.model_reviews) ? payload.model_reviews.map(modelReview).join('') : '';
        const recent = Array.isArray(payload.recent) ? payload.recent.map(recentRun).join('') : '';
        return historyBox('clean', reviews) + historyBox('models', models ? `<ul class="feed">${models}</ul>` : '')
            + historyBox('recent', recent ? `<ul class="feed">${recent}</ul>` : '');
    }

    // Match the mockup's narrow subsection navigation and wide all-section layout.
    function section(name, content, current) {
        const title = name === 'batch' ? 'batch' : name;
        return `<section class="sec sub${name === current ? ' on' : ''}${['batch', 'history'].includes(name) ? ' span2' : ''}">
            <h3 class="sec-h">${text(title)}</h3>${content}</section>`;
    }

    // Render solely from the documented state and this screen's retained form draft.
    function render(state) {
        const payload = state.agentRuns || {};
        const current = state.ui.sub || 'batch';
        const tabs = [['batch', 'batchTab'], ['runners', 'runners'], ['new', 'newTab'], ['history', 'history']];
        return `<div class="subs span2"><div class="subnav span2"><div class="pseg" role="group" aria-label="${text('title')}">
            ${tabs.map(([name, label]) => `<button data-act="agents.sub" data-arg="${name}" aria-pressed="${current === name}">${text(label)}</button>`).join('')}
            </div></div>${payload.error ? `<p role="alert">${FK.esc(payload.error)}</p>` : ''}
            ${section('batch', renderBatch(), current)}${section('runners', renderRunners(payload), current)}
            ${section('new', renderNew(), current)}${section('history', renderHistory(payload), current)}</div>`;
    }

    // Changing identity invalidates the previous diff or plan acknowledgement.
    function updateField(field, element) {
        if (!(field in draft) && field !== 'planReviewed') return;
        const value = element.type === 'checkbox' ? element.checked : element.value;
        if (draft[field] === value) return;
        draft[field] = value;
        if (['branch', 'report'].includes(field)) draft.reviewed = false;
        if (['plan', 'project'].includes(field)) draft.planReviewed = false;
        FK.render();
    }

    // Only a deliberate button press posts a terminal launch request.
    function start(kind, resume = false) {
        if (!Object.hasOwn(COMMANDS, kind) || !canStart(kind)) {
            FK.toast(FK.t('agents.required'));
            return;
        }
        const args = launchArguments(kind);
        if (resume) args.push('--resume', draft.report);
        FK.post({type: 'agentStart', kind, args});
    }

    // The host remains responsible for its mandatory merge confirmation modal.
    function merge() {
        if (!draft.reviewed || !draft.branch.trim() || !draft.report.trim()) return;
        FK.post({type: 'merge', branch: draft.branch, report: draft.report});
        draft.sheet = '';
        draft.reviewed = false;
        FK.render();
    }

    // Register all delegated actions without adding document-wide listeners.
    Object.assign(FK.actions, {
        'agents.field': updateField,
        'agents.sub': name => { FK.state.ui.sub = name; FK.render(); },
        'agents.kind': kind => { draft.kind = kind; FK.render(); },
        'agents.toggle': (name, element) => FK.post({type: 'config', action: 'agentRunSet', name, enabled: element.checked}),
        'agents.retry': name => FK.post({type: 'config', action: 'agentRunResume', name}),
        'agents.sheet': kind => { draft.sheet = kind; draft.reviewed = false; FK.render(); },
        'agents.close': () => { draft.sheet = ''; draft.reviewed = false; FK.render(); },
        'agents.start': kind => start(kind),
        'agents.resume': () => start('batch', true),
        'agents.merge': merge
    });
    FK.screens.agents = {render};
})();
