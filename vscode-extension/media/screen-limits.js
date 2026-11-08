// Render the limits screen from backend readings and cost counters.
// Keep provider quotas unknown: local run counters cannot reveal a subscription balance.
(function () {
  'use strict';
  const FK = window.FK;
  const PERCENT_MAX = 100;
  const WARNING_PERCENT = 90;
  const SECONDS_PER_MINUTE = 60;
  const MILLISECONDS_PER_SECOND = 1000;
  const HISTORY_DAYS = 7;
  const CHART = Object.freeze({ width: 280, height: 110, baseline: 86, top: 18, bar: 26 });
  const RUNNERS = Object.freeze(['codex', 'agy', 'opencode']);
  const CATEGORIES = Object.freeze(['delegation', 'orchestrator']);
  const PERIODS = Object.freeze(['daily', 'monthly']);
  FK.addStrings({
    'limits.claude': 'Limit Claude', 'limits.session': 'Sesja 5 h',
    'limits.week': 'Tydzień', 'limits.unknown': 'Brak danych',
    'limits.read': 'Odczytaj (~9 s)', 'limits.mark': 'Ustaw znacznik',
    'limits.readHelp': 'Odczyt uruchamia oficjalny klient claude -p /usage (około 9 s). Korzystaj oszczędnie.',
    'limits.age': 'Odczyt sprzed {0} min', 'limits.fresh': 'Odczyt jest świeży; kolejny może nie pokazać zmian.',
    'limits.reset': 'Reset: {0}', 'limits.delta': 'Od znacznika: {0} pkt proc.',
    'limits.newWindow': 'Brak porównania ze znacznikiem w tym oknie.',
    'limits.marker': 'Znacznik startu: {0}',
    'limits.context': 'Okno kontekstu modelu lokalnego',
    'limits.tokens': '{0} / {1} tokenów · od 85% warto zacząć nową sesję',
    'limits.contextEmpty': 'Brak aktualnego odczytu wypełnienia okna kontekstu.',
    'limits.spend': 'Wydatki i limity', 'limits.delegation': 'Delegacja (pomocnicy)',
    'limits.orchestrator': 'Orkiestrator zewnętrzny', 'limits.daily': 'Dziś',
    'limits.monthly': 'Ten miesiąc', 'limits.unlimited': 'bez limitu',
    'limits.capHelp': 'Puste pole usuwa limit. Kwoty w USD; zero blokuje płatne wywołania.',
    'limits.warning': 'Po osiągnięciu limitu płatne wywołania tej kategorii zostaną pominięte. Darmowe i lokalne działają dalej.',
    'limits.edit': 'Zmień limity', 'limits.capLabel': '{0} · {1} (USD)',
    'limits.save': 'Zapisz', 'limits.invalid': 'Wpisz nieujemną kwotę w USD albo pozostaw puste pole.',
    'limits.runners': 'Limity wykonawców', 'limits.codex': 'Codex',
    'limits.agy': 'agy (Antigravity)', 'limits.opencode': 'opencode',
    'limits.runnerHelp': 'Dostawcy nie udostępniają pozostałego limitu. Pokazujemy dzisiejszy licznik uruchomień (UTC) i pauzę po odmowie, bez zgadywania limitów planu.',
    'limits.todayRuns': 'Dziś: {0} uruchomień', 'limits.providerUnknown': 'Limit dostawcy nieznany',
    'limits.paused': 'Pauza · ponowienie: {0}', 'limits.pauseMinutes': 'Pauza · pozostało {0} min',
    'limits.probing': 'Próba po odmowie dostawcy', 'limits.retry': 'Spróbuj teraz',
    'limits.chart': 'Koszt delegacji, 7 dni', 'limits.chartTotal': 'Koszt delegacji z dostępnych dni: {0}',
    'limits.targets': 'Dziś według celu', 'limits.target': 'Cel',
    'limits.calls': 'Wywołania', 'limits.cost': 'Koszt (USD)', 'limits.noCalls': 'Brak wywołań.',
    'limits.pass': 'Skuteczność pomocników, 7 dni',
    'limits.passEmpty': 'pass@1 / pass@3: brak statystyk i liczebności próbek w danych panelu.',
    'limits.passHelp': 'Wyniki wymagają liczby zadań n dla każdego rodzaju. Próbki poniżej 10 zadań należy traktować ostrożnie.',
    'limits.prices': 'Ceny teraz', 'limits.model': 'Model',
    'limits.input': 'Wejście / 1 mln', 'limits.cache': 'Z pamięci / 1 mln',
    'limits.output': 'Wyjście / 1 mln', 'limits.priceHelp': 'USD za milion tokenów; ceny z konfiguracji dostawców.',
    'limits.equivalent': 'Te same tokeny na Sonnet (szacunek bez rabatu za pamięć): {0}',
  });

  // Escape translations too, so future catalogs cannot insert markup.
  function text(key, ...values) { return FK.esc(FK.t('limits.' + key, ...values)); }

  // Missing numeric readings must never turn into zero usage.
  function isNumber(value) { return typeof value === 'number' && Number.isFinite(value); }

  // Preserve small paid calls with four decimal places in USD.
  function money(value) {
    if (!isNumber(value)) return text('unknown');
    return FK.esc(new Intl.NumberFormat('pl-PL', {
      style: 'currency', currency: 'USD', maximumFractionDigits: 4,
    }).format(value));
  }

  // Clamp visual percentages without changing the original displayed measurement.
  function percent(value) { return Math.min(PERCENT_MAX, Math.max(0, value)); }

  // Use the same section and card structure as the approved mockup.
  function section(title, content) {
    return `<section class="sec"><h3 class="sec-h">${text(title)}</h3><div class="box form">${content}</div></section>`;
  }

  // Buttons use the core's delegated action handler.
  function button(label, action, disabled = false) {
    return `<button class="btn sec sm" data-act="limits.${action}"${disabled ? ' disabled' : ''}>${text(label)}</button>`;
  }

  // Epoch timestamps arrive in seconds; provider reset descriptions are already text.
  function timestamp(value) {
    if (!isNumber(value) || value <= 0) return text('unknown');
    return FK.esc(new Date(value * MILLISECONDS_PER_SECOND).toLocaleString('pl-PL'));
  }

  // Baselines are comparable only until the corresponding provider window resets.
  function usageRow(usage, windowName, label) {
    const reading = usage.last || {};
    const value = reading[windowName + '_pct'];
    const delta = (usage.delta || {})[windowName + '_pct'];
    const baseline = (usage.baseline || {})[windowName + '_pct'];
    const marker = isNumber(delta) && isNumber(baseline)
      ? `<i style="left:${percent(baseline)}%" title="${text('marker', timestamp(usage.baseline.read_at))}"></i>` : '';
    const meter = isNumber(value) ? markedMeter(value, text(label), marker) : '';
    return `<div class="mrow"><div class="mtop"><span>${text(label)}</span><b class="num">${isNumber(value) ? FK.esc(value) + '%' : text('unknown')}</b></div>${meter}
      <div class="msub">${text('reset', reading[windowName + '_resets'] || FK.t('limits.unknown'))}</div>
      <div class="msub">${isNumber(delta) ? text('delta', delta) : text('newWindow')}</div></div>`;
  }

  // The baseline line is an annotation, not a second usage measurement.
  function markedMeter(value, label, marker) {
    return `<div class="meter" role="meter" aria-label="${label}" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${percent(value)}"><span class="${value >= WARNING_PERCENT ? 'warn' : ''}" style="width:${percent(value)}%"></span>${marker}</div>`;
  }

  // Reading and marking use existing config commands, including their host busy feedback.
  function renderUsage(state) {
    const usage = state.agentRuns?.usage || {};
    const age = isNumber(usage.age_s) ? text('age', Math.round(usage.age_s / SECONDS_PER_MINUTE)) : text('unknown');
    const fresh = isNumber(usage.age_s) && usage.age_s < SECONDS_PER_MINUTE;
    return section('claude', `<div class="meters">${usageRow(usage, 'session', 'session')}${usageRow(usage, 'week', 'week')}</div>
      <div class="btns"><span class="desc">${age}</span>${button('read', 'read', !!state.busy)}${button('mark', 'mark', !usage.last || !!state.busy)}</div>
      <p class="fine">${text('readHelp')}</p>${fresh ? `<p class="fine">${text('fresh')}</p>` : ''}`);
  }

  // Context is a recent gateway reading, not the server's configured capacity alone.
  function renderContext(status) {
    const context = status.context;
    if (!context || !isNumber(context.tokens) || !isNumber(context.window) || context.window <= 0) {
      return section('context', `<p class="desc">${text('contextEmpty')}</p>`);
    }
    const fill = PERCENT_MAX * context.tokens / context.window;
    return section('context', `<div class="mtop"><b>${FK.esc(status.server?.model || '')}</b><span class="num">${Math.round(fill)}%</span></div>
      ${FK.meter(percent(fill), { label: FK.t('limits.context') })}<p class="msub num">${text('tokens', context.tokens, context.window)}</p>`);
  }

  // Null means unlimited; an absent cap means the backend has not supplied it.
  function capRow(row, period) {
    const spent = row[period === 'daily' ? 'day_usd' : 'month_usd'];
    const cap = row[period + '_cap'];
    const fill = isNumber(spent) && isNumber(cap) ? (cap > 0 ? PERCENT_MAX * spent / cap : PERCENT_MAX) : null;
    const capText = cap === null ? text('unlimited') : money(cap);
    return `<div class="mrow"><div class="mtop"><span>${text(period)}</span><span class="num">${money(spent)} / ${capText}</span></div>
      ${fill === null ? '' : FK.meter(percent(fill), { label: FK.t('limits.' + period), kind: fill >= WARNING_PERCENT ? 'warn' : '' })}
      ${fill !== null && fill >= WARNING_PERCENT ? `<p class="msub">${text('warning')}</p>` : ''}</div>`;
  }

  // Each cap is saved independently because budgetSet changes one field per message.
  function capEditor(category, period, row) {
    const cap = row[period + '_cap'];
    const identifier = `limits-${category}-${period}`;
    const label = text('capLabel', FK.t('limits.' + category), FK.t('limits.' + period));
    return `<div class="f"><label for="${identifier}">${label}</label><input id="${identifier}" type="number" min="0" step="any" value="${isNumber(cap) ? cap : ''}" placeholder="${text('unlimited')}">
      <button class="btn sec sm" data-act="limits.save" data-arg="${category}:${period}" aria-label="${text('save')} · ${label}">${text('save')}</button></div>`;
  }

  // Keep delegation and main-loop spend visibly separate.
  function renderBudget(budget) {
    const rows = CATEGORIES.map(category => `<b>${text(category)}</b>${PERIODS.map(period => capRow(budget[category] || {}, period)).join('')}`).join('');
    const editors = CATEGORIES.map(category => PERIODS.map(period => capEditor(category, period, budget[category] || {})).join('')).join('');
    return section('spend', `${rows}<details class="more"><summary>${text('edit')}</summary><div class="form"><div class="grid2">${editors}</div><p class="fine">${text('capHelp')}</p></div></details>`);
  }

  // Only the provider refusal pause and its retry time are observable.
  function runnerRow(name, runner) {
    const paused = isNumber(runner.paused_for_s) && runner.paused_for_s > 0;
    let status = text('providerUnknown');
    if (runner.probing) status = text('probing');
    if (paused) status = runner.retry_at > 0 ? text('paused', timestamp(runner.retry_at))
      : text('pauseMinutes', Math.ceil(runner.paused_for_s / SECONDS_PER_MINUTE));
    const count = isNumber(runner.runs_today) ? runner.runs_today : FK.t('limits.unknown');
    return `<div class="r1"><b>${text(name)}</b><span>${FK.ic(paused ? 'pause' : 'info')}${status}</span><span class="desc">${text('todayRuns', count)}</span>
      ${paused ? `<button class="btn sec sm" data-act="limits.retry" data-arg="${name}">${text('retry')}</button>` : ''}</div>`;
  }

  // No daily_limit field is displayed as if it were a provider quota.
  function renderRunners(runners) {
    return section('runners', `<div class="rl">${RUNNERS.map(name => runnerRow(name, runners[name] || {})).join('')}</div><p class="fine">${text('runnerHelp')}</p>`);
  }

  // Bar height is cost / maximum cost, in SVG units; zero stays visibly zero.
  function chartBar(day, index, maximum, count) {
    const slotWidth = CHART.width / count;
    const height = day.cost / maximum * (CHART.baseline - CHART.top);
    const position = slotWidth * index + slotWidth / 2;
    const top = CHART.baseline - height;
    return `<g><title>${FK.esc(day.day)}: ${money(day.cost)}</title><rect x="${position - CHART.bar / 2}" y="${top}" width="${CHART.bar}" height="${height}" rx="2" fill="${index === count - 1 ? 'var(--accent)' : 'var(--bar)'}"/>
      <text class="v" x="${position}" y="${top - 4}" text-anchor="middle">${FK.esc(day.cost.toFixed(2))}</text><text x="${position}" y="${CHART.baseline + 14}" text-anchor="middle">${FK.esc(String(day.day).slice(5))}</text></g>`;
  }

  // Missing days are not fabricated; the backend normally supplies exactly seven.
  function renderChart(delegations) {
    const days = (Array.isArray(delegations.days) ? delegations.days : []).slice(-HISTORY_DAYS);
    const valid = days.filter(day => day && isNumber(day.cost) && day.cost >= 0);
    if (!valid.length) return section('chart', `<p class="desc">${text('unknown')}</p>`);
    const maximum = Math.max(...valid.map(day => day.cost)) || 1;
    const total = valid.reduce((sum, day) => sum + day.cost, 0);
    const bars = valid.map((day, index) => chartBar(day, index, maximum, valid.length)).join('');
    return section('chart', `<svg class="chart" viewBox="0 0 ${CHART.width} ${CHART.height}" role="img" aria-label="${text('chartTotal', FK.t('limits.cost') + ': ' + total)}"><line x1="0" x2="${CHART.width}" y1="${CHART.baseline}" y2="${CHART.baseline}" stroke="var(--line2)"/>${bars}</svg>`);
  }

  // Table cells are escaped at the boundary, including provider and model names.
  function table(headers, rows) {
    return `<table class="ttable"><thead><tr>${headers.map(key => `<th scope="col">${text(key)}</th>`).join('')}</tr></thead><tbody>${rows}</tbody></table>`;
  }

  // An empty successful response differs from a missing response.
  function renderTargets(delegations) {
    const targets = delegations.today?.by_target;
    const rows = Object.entries(targets || {}).map(([name, row]) => `<tr><td class="mono">${FK.esc(name)}</td><td class="r">${isNumber(row.calls) ? row.calls : text('unknown')}</td><td class="r">${money(row.cost)}</td></tr>`).join('');
    const equivalent = delegations.claude_equivalent?.today?.['sonnet-5.5'];
    const comparison = isNumber(equivalent) ? `<p class="desc">${text('equivalent', equivalent)}</p>` : '';
    return section('targets', `${rows ? table(['target', 'calls', 'cost'], rows) : `<p class="desc">${text(targets ? 'noCalls' : 'unknown')}</p>`}${comparison}`);
  }

  // Prices are already effective for the current tariff in the backend payload.
  function priceRows(provider) {
    return Object.entries(provider.models || {}).map(([alias, model]) => {
      const price = model.price || {};
      return `<tr><td class="mono">${FK.esc(provider.provider)}:${FK.esc(alias)}</td><td class="r">${money(price.input_miss)}</td><td class="r">${money(price.input_hit)}</td><td class="r">${money(price.output)}</td></tr>`;
    }).join('');
  }

  // Native details keeps infrequently needed pricing folded by default.
  function renderPrices(prices) {
    const rows = (prices.providers || []).map(priceRows).join('');
    return `<section class="sec"><details class="more box"><summary>${text('prices')}</summary><div class="form">${rows ? table(['model', 'input', 'cache', 'output'], rows) : `<p class="desc">${text('unknown')}</p>`}<p class="fine">${text('priceHelp')}</p></div></details></section>`;
  }

  // pass@k cannot be inferred from recent agent runs or clean-merge reviews.
  function renderLimits(state) {
    const status = state.status || {};
    const delegations = state.delegations || {};
    return renderUsage(state) + renderContext(status) + renderBudget(status.budget || {})
      + renderRunners(state.agentRuns?.runners || {}) + renderChart(delegations)
      + renderTargets(delegations) + section('pass', `<p class="desc">${text('passEmpty')}</p><p class="fine">${text('passHelp')}</p>`)
      + renderPrices(status.prices || {});
  }

  // Validate the selected field before posting the existing budgetSet message.
  function saveCap(argument, element) {
    const [category, period] = String(argument).split(':');
    if (!CATEGORIES.includes(category) || !PERIODS.includes(period)) return;
    const input = element.closest('.f').querySelector('input');
    const value = input.value.trim();
    if (!input.checkValidity() || (value !== '' && (!Number.isFinite(Number(value)) || Number(value) < 0))) {
      FK.toast(FK.t('limits.invalid'));
      return;
    }
    FK.post({ type: 'config', action: 'budgetSet', category, period, value });
  }

  // Restrict retries to the three runners accepted by the backend.
  function retryRunner(name) {
    if (RUNNERS.includes(name)) FK.post({ type: 'config', action: 'agentRunResume', name });
  }

  // Request a fresh reading through the official-client backend action.
  function readUsage() { FK.post({ type: 'config', action: 'usageRefresh' }); }

  // Mark the last successful reading rather than estimating a baseline locally.
  function markUsage() { FK.post({ type: 'config', action: 'usageMark' }); }

  FK.screens.limits = { render: renderLimits };
  Object.assign(FK.actions, {
    'limits.read': readUsage, 'limits.mark': markUsage,
    'limits.save': saveCap, 'limits.retry': retryRunner,
  });
}());
