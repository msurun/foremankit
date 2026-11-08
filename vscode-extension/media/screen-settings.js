// Settings for the ForemanKit webview, using the existing host message protocol.
// Missing backend settings stay visibly unknown rather than borrowing the mockup's sample data.
{
  'use strict';
  // CLI leads run in a separate terminal session, hidden until the owner decides
  const SHOW_CLI_LEADS = false;
  const FK = window.FK;
  const LEAD_VENDORS = ['claude', 'external', 'codex', 'agy', 'opencode'];
  const CLI_LEAD_CEILINGS = { codex: 'internal', agy: 'internal', opencode: 'normal' };
  const EFFORT_LEVELS = ['low', 'medium', 'high', 'xhigh', 'max'];
  const DEFAULT_NIGHT_HOURS = 8;
  const DEFAULT_NIGHT_CONTINUES = 20;
  const DELEGATION_SOURCES = ['deepseek', 'gemini', 'free', 'local', 'agy'];
  const PROFILE_NUMBERS = [
    ['ctx', 2048, 262144, 1024], ['ncmoe', 0, 99, 1], ['threads', 1, 64, 1],
    ['think_budget', 0, 32768, 1], ['temp', 0, 2, 0.1],
  ];
  const drafts = { model: '', fields: {}, hours: DEFAULT_NIGHT_HOURS, max: null };
  const expanded = new Set();
  let pendingPreset = '';

  FK.addStrings({
    'settings.lead.title': 'Kto prowadzi',
    'settings.lead.claude': 'Claude', 'settings.lead.external': 'Zewnętrzny',
    'settings.lead.codex': 'Codex', 'settings.lead.agy': 'Antigravity',
    'settings.lead.opencode': 'opencode',
    'settings.lead.ceiling': 'Limit danych: {0}',
    'settings.lead.available': 'Dostępny', 'settings.lead.unavailable': 'Niedostępny',
    'settings.lead.unknown': 'Stan nieznany',
    'settings.lead.installed': 'Reguły zainstalowane',
    'settings.lead.missing': 'Reguły niezainstalowane',
    'settings.lead.launch': 'Uruchom lidera w terminalu',
    'settings.lead.install': 'Zainstaluj reguły',
    'settings.lead.uninstall': 'Odinstaluj reguły',
    'settings.lead.repo': 'Poziom danych repozytorium: {0}',
    'settings.lead.warning': 'Repozytorium bez .foremankit/sensitivity jest traktowane jako private. Żaden lider CLI nie może pracować z danymi private.',
    'settings.lead.refused': 'Odmowa uruchomienia: {0}',
    'settings.claudeHelp': 'Prosto do Anthropic. Router nieużywany.',
    'settings.externalHelp': 'DeepSeek i Gemini w wyborze modelu; model lokalny i Kaggle przez router. Klucze w .env.',
    'settings.custom': 'Konfiguracja niestandardowa',
    'settings.reload': 'Przełączenie może przeładować okno VS Code',
    'settings.reloadHelp': 'Przeładowanie zatrzyma odpowiedź Claude Code, podagentów i zadania w tle. Host poprosi o potwierdzenie przed przeładowaniem.',
    'settings.confirm': 'Przełącz…', 'settings.cancel': 'Anuluj',
    'settings.modelProvider': 'Model {0}',
    'settings.auto': 'auto (flash, pro po błędach)',
    'settings.escalationHelp': 'Auto podnosi poziom po powtarzających się błędach narzędzi. Wybrany model pozostaje przypięty.',
    'settings.tier': 'Teraz: {0} ({1})', 'settings.noRequest': 'Brak odczytu bieżącego modelu.',
    'settings.delegation': 'Pomocnicy (delegacja)', 'settings.all': 'Delegacja',
    'settings.allHelp': 'Wyłączona = wszystko robi orkiestrator.',
    'settings.deepseek': 'DeepSeek', 'settings.deepseekHelp': 'Płatna delegacja przez DeepSeek; poziom danych zgodnie z konfiguracją.',
    'settings.gemini': 'Gemini', 'settings.geminiHelp': 'Płatna delegacja przez Gemini; poziom danych zgodnie z konfiguracją.',
    'settings.free': 'Darmowe chmury', 'settings.freeHelp': 'Groq, OpenRouter, Mistral; dostęp zależy od konfiguracji.',
    'settings.local': 'Modele lokalne', 'settings.localHelp': 'Węzły laboratorium zgodnie z ich poziomem danych.',
    'settings.agy': 'Antigravity', 'settings.agyHelp': 'Delegacja przez Antigravity; niezależna od przebiegów agentów.',
    'settings.supervisor': 'Nadzorca zadań bulk_code', 'settings.haiku': 'Haiku',
    'settings.automatic': 'Auto',
    'settings.supervisorHelp': 'Auto: Antigravity dla zadań wieloplikowych i z dużą liczbą testów, Haiku dla reszty.',
    'settings.folder': 'Folder i dane', 'settings.unknown': 'Nieznane',
    'settings.folderHelp': 'Backend nie przekazuje poziomu z .foremankit/sensitivity ani akcji jego zmiany. Deklarujesz go samodzielnie w pliku folderu.',
    'settings.private': 'private — niedostępne dla agentów',
    'settings.night': 'Nocny przebieg', 'settings.nightSwitch': 'Pracuj bez nadzoru',
    'settings.nightDisabled': 'Niedostępne: nocny przebieg działa tylko, gdy główną pętlę prowadzi model lokalny lub Kaggle.',
    'settings.nightHelp': 'Kontynuuje plan do pliku DONE, końca czasu lub limitu kontynuacji.',
    'settings.hours': 'Godzin od włączenia', 'settings.max': 'Maks. kontynuacji',
    'settings.nightProgress': 'Kontynuacje: {0}/{1}',
    'settings.rare': 'Rzadziej', 'settings.parameters': 'Model lokalny: parametry',
    'settings.model': 'Model lokalny', 'settings.noModels': 'Brak modeli lokalnych.',
    'settings.ctx': 'Kontekst (tokeny)', 'settings.ncmoe': 'Eksperci na CPU (ncmoe)',
    'settings.threads': 'Wątki', 'settings.think_budget': 'Budżet myślenia (tokeny)',
    'settings.temp': 'Temperatura', 'settings.kv_cache': 'Pamięć KV',
    'settings.reasoning': 'Myślenie przy starcie', 'settings.default': 'Domyślna wartość',
    'settings.on': 'Włączone', 'settings.off': 'Wyłączone',
    'settings.effort': 'Myślenie przy poziomie wysiłku',
    'settings.parameterHelp': 'Puste pole = domyślna wartość startera. Zmiany działają od następnego startu serwera. Strojenie nadpisuje kontekst, ncmoe i wątki.',
    'settings.save': 'Zapisz w profilu', 'settings.tune': 'Dostrój model…',
    'settings.profileLanguage': 'Profil i język', 'settings.profile': 'Profil',
    'settings.language': 'Język panelu',
    'settings.profileHelp': 'Backend nie przekazuje aktywnego profilu ani języka i nie udostępnia ich zmiany. Język hosta ustawia FOREMANKIT_LANG.',
    'settings.diagnostics': 'Diagnostyka i pliki', 'settings.routerUp': 'Router działa · :{0}',
    'settings.routerDown': 'Router nie działa', 'settings.direct': 'Tryb bezpośredni…',
    'settings.routerNormal': 'Włącz router…', 'settings.issues': 'Problemy konfiguracji',
    'settings.noIssues': 'Brak zgłoszonych problemów.', 'settings.fix': 'Napraw…',
    'settings.unavailableFiles': 'routing.yaml, nodes.yaml i calls.jsonl: host nie udostępnia otwierania tych plików.',
    'settings.invalidNight': 'Podaj dodatni czas i całkowity limit kontynuacji (co najmniej 1).',
    'settings.chooseModel': 'Najpierw wybierz model lokalny.',
    'settings.changed': 'Wysłano zmianę ustawienia.',
  });

  // Translate before escaping so interpolated backend values remain plain text.
  function text(key, ...values) {
    return FK.esc(FK.t('settings.' + key, ...values));
  }

  // Keep every section aligned with the approved shared stylesheet.
  function section(title, content) {
    return `<section class="sec"><h3 class="sec-h">${text(title)}</h3><div class="box">${content}</div></section>`;
  }

  // Buttons use the core's delegated actions, including file links.
  function button(label, action, argument = '') {
    return `<button class="btn sec sm" data-act="settings.${action}" data-arg="${FK.esc(argument)}">${text(label)}</button>`;
  }

  // Native checkboxes provide keyboard access and the actual checked value on change.
  function toggleControl(name, value, label, disabled = false) {
    return `<input type="checkbox" data-act="settings.${name}" aria-label="${text(label)}"${value ? ' checked' : ''}${disabled ? ' disabled' : ''}>`;
  }

  // Unknown switches must not look like a confirmed off setting.
  function switchRow(name, value, label, help) {
    const unknown = typeof value !== 'boolean';
    return `<div class="swrow"><span class="lbl">${text(label)}</span>${toggleControl(name, value, label, unknown)}<p class="desc">${unknown ? text('unknown') + '. ' : ''}${text(help)}</p></div>`;
  }

  // A pending choice explains consequences before the host's reload confirmation.
  function presetConfirmation() {
    if (!pendingPreset) return '';
    return `<div class="banner warn"><div><b>${text('reload')}</b><p class="desc">${text('reloadHelp')}</p><div class="btns">${button('confirm', 'applyPreset')}${button('cancel', 'cancelPreset')}</div></div></div>`;
  }

  // Render only model tiers actually offered by the current provider configuration.
  function escalationSelector(provider) {
    const options = (provider.modes || []).map(mode => ({
      value: mode.name, label: mode.name === 'auto' ? FK.t('settings.auto') : mode.label,
    }));
    return selectField({ label: FK.t('settings.modelProvider', provider.provider),
      action: 'escalation', argument: provider.provider, value: provider.control, options });
  }

  /** Describe backend CLI status without treating absent fields as confirmed values. */
  function leadStatus(vendor, entry) {
    if (!SHOW_CLI_LEADS || !CLI_LEAD_CEILINGS[vendor]) return '';
    const availability = typeof entry.available === 'boolean' ?
      (entry.available ? 'available' : 'unavailable') : 'unknown';
    const rules = typeof entry.rules_installed === 'boolean' ?
      (entry.rules_installed ? 'installed' : 'missing') : 'unknown';
    return `<span class="desc">${text('lead.ceiling', entry.ceiling || CLI_LEAD_CEILINGS[vendor])}
      · ${text('lead.' + availability)} · ${text('lead.' + rules)}</span>`;
  }

  /** Render one keyboard-accessible lead choice using the persisted selection. */
  function leadOption(vendor, lead, busy) {
    const entry = (lead.vendors || []).find(item => item.id === vendor) || {};
    return `<label class="opt"><input type="radio" name="settings-lead"
      data-act="settings.lead.set" data-arg="${vendor}"${lead.lead === vendor ? ' checked' : ''}${busy ? ' disabled' : ''}>
      <b>${text('lead.' + vendor)}</b>${leadStatus(vendor, entry)}</label>`;
  }

  /** Offer global rules management independently of whether the CLI binary exists. */
  function leadControls(lead, busy) {
    if (!SHOW_CLI_LEADS || !CLI_LEAD_CEILINGS[lead.lead]) return '';
    const entry = (lead.vendors || []).find(item => item.id === lead.lead) || {};
    const mode = entry.rules_installed === true ? 'uninstall' : 'install';
    const disabled = busy ? ' disabled' : '';
    return `<div class="btns"><button data-act="settings.lead.launch"
      data-arg="${lead.lead}"${disabled}>${text('lead.launch')}</button>
      <button data-act="settings.lead.rules" data-arg="${lead.lead}"${disabled}>
      ${text('lead.' + mode)}</button></div>`;
  }

  /** Keep CLI privacy and launch feedback together so the feature flag hides both. */
  function renderCliLeadDetails(lead, busy) {
    if (!SHOW_CLI_LEADS) return '';
    const refusal = lead.launch?.ok === false ?
      `<p role="alert">${text('lead.refused', lead.launch.reason || FK.t('settings.lead.unknown'))}</p>` : '';
    return `<p class="desc">${text('lead.repo', lead.repo_sensitivity || FK.t('settings.lead.unknown'))}</p>
      ${lead.repo_sensitivity && lead.repo_sensitivity !== 'private' ? '' : `<p class="banner warn">${text('lead.warning')}</p>`}
      ${leadControls(lead, busy)}${refusal}`;
  }

  /** Render preset choices and include terminal leads only when explicitly enabled. */
  function renderLead(state) {
    const lead = { ...state.lead, lead: selectedLead(state) };
    const vendors = LEAD_VENDORS.filter(vendor => SHOW_CLI_LEADS || !CLI_LEAD_CEILINGS[vendor]);
    const options = vendors.map(vendor => leadOption(vendor, lead, state.busy) +
      (vendor === 'external' && lead.lead === vendor ? renderExternalModels(state) : '')).join('');
    return `<fieldset class="lead-settings" aria-label="${text('lead.title')}">${options}
      ${renderCliLeadDetails(lead, state.busy)}</fieldset>`;
  }

  /** Prefer CLI selection; Claude and router state belong to the preset protocol. */
  function selectedLead(state) {
    if (pendingPreset) return pendingPreset;
    if (CLI_LEAD_CEILINGS[state.lead?.lead]) {
      return SHOW_CLI_LEADS ? state.lead.lead : state.status?.preset?.current;
    }
    return state.status?.preset?.current || state.lead?.lead;
  }

  /** Keep router model controls and their explanations beneath the external choice. */
  function renderExternalModels(state) {
    const providers = state.status?.prices?.escalation || [];
    const tier = state.status?.prices?.tier;
    return `<div class="form"><p class="desc">${text('externalHelp')}</p>
      <div class="grid2">${providers.map(escalationSelector).join('')}</div>
      <p class="desc">${providers.length ? text('escalationHelp') : text('unknown')}</p>
      <p class="fine">${tier ? text('tier', tier.alias, tier.tier) : text('noRequest')}</p></div>`;
  }

  // Orchestrator changes use presets because that path owns reload and sensitivity checks.
  function renderOrchestrator(state) {
    const preset = state.status?.preset || {};
    return section('lead.title', `${renderLead(state)}
      ${selectedLead(state) === 'claude' ? `<p class="desc">${text('claudeHelp')}</p>` : ''}
      ${preset.current === 'custom' ? `<p class="desc">${text('custom')}</p>` : ''}
      ${presetConfirmation()}`);
  }

  // The master state is derived because the backend returns source switches only.
  function delegationEnabled(switches) {
    if (DELEGATION_SOURCES.some(name => switches[name] === true)) return true;
    if (DELEGATION_SOURCES.every(name => switches[name] === false)) return false;
    return undefined;
  }

  // Separate provider switches follow the real category names returned by panel.py.
  function renderDelegation(status) {
    const switches = status.delegation || {};
    const categories = ['all', ...DELEGATION_SOURCES];
    const rows = categories.map(name => switchRow('delegation.' + name,
      name === 'all' ? delegationEnabled(switches) : switches[name],
      name, name + 'Help')).join('');
    const supervisors = [['haiku', 'haiku'], ['agy', 'agy'], ['auto', 'automatic']];
    const choices = supervisors.map(([value, label]) =>
      `<button data-act="settings.supervisor" data-arg="${value}" aria-pressed="${status.supervisor === value}">${text(label)}</button>`).join('');
    return section('delegation', `${rows}<div class="swrow"><span class="lbl">${text('supervisor')}</span>
      <div class="pseg" role="group" aria-label="${text('supervisor')}">${choices}</div>
      <p class="desc">${text('supervisorHelp')}</p></div>`);
  }

  // No sensitivity read/write message exists in the current host protocol.
  function renderFolder() {
    return section('folder', `<div class="form">${FK.pill('mute', 'shield', FK.t('settings.unknown'))}
      <p class="desc">${text('folderHelp')}</p><label class="check"><input type="radio" disabled> ${text('private')}</label></div>`);
  }

  // Reusable selectors accept already translated labels and escape every payload value.
  function selectField(field) {
    const options = field.options.map(option => `<option value="${FK.esc(option.value)}"${option.value === field.value ? ' selected' : ''}>${FK.esc(option.label)}</option>`).join('');
    const unknown = field.options.some(option => option.value === field.value) ? '' :
      `<option value="" selected disabled>${text('unknown')}</option>`;
    return `<label class="f">${FK.esc(field.label)}<select data-act="settings.${field.action}" data-arg="${FK.esc(field.argument || '')}"${field.disabled ? ' disabled' : ''}>${unknown}${options}</select></label>`;
  }

  // Numeric constraints mirror the Python profile validator, in tokens, threads or scalar units.
  function numberField(field) {
    return `<label class="f">${text(field.label)}<input type="number" data-act="settings.${field.action}" data-arg="${FK.esc(field.name)}" value="${FK.esc(field.value ?? '')}" min="${field.min}"${field.max === undefined ? '' : ` max="${field.max}"`} step="${field.step}"${field.disabled ? ' disabled' : ''}></label>`;
  }

  // driver_local is authoritative: an external cloud mode also cannot drive the night hook.
  function renderNight(status) {
    const night = status.night || {};
    const mode = status.orchestrator_mode?.mode || status.preset?.state?.mode;
    const disabled = mode === 'claude' || night.driver_local !== true;
    const hours = numberField({ label: 'hours', action: 'nightDraft', name: 'hours',
      value: drafts.hours, min: 0.5, step: 0.5, disabled });
    const maximum = numberField({ label: 'max', action: 'nightDraft', name: 'max',
      value: drafts.max ?? night.max_continues ?? DEFAULT_NIGHT_CONTINUES,
      min: 1, step: 1, disabled });
    return `<div class="swrow"><span class="lbl">${text('nightSwitch')}</span>
      ${toggleControl('night', night.enabled, 'night', disabled)}
      <p class="desc">${text(disabled ? 'nightDisabled' : 'nightHelp')}</p></div>
      <div class="form grid2">${hours}${maximum}</div><p class="fine">${night.line ? FK.esc(night.line) : text('unknown')}</p>`;
  }

  // Local drafts prevent polling from discarding a partly edited model profile.
  function selectedModel(state) {
    const models = Array.isArray(state.models) ? state.models : [];
    return models.find(model => model.file === drafts.model) || models[0];
  }

  // Profile values are editable only after a real local model has been selected.
  function renderProfileFields(model) {
    const fields = { ...model, ...(drafts.fields[model.file] || {}) };
    const numbers = PROFILE_NUMBERS.map(([name, min, max, step]) => numberField({
      name, min, max, step, label: name, action: 'profileDraft', value: fields[name],
    })).join('');
    const cache = ['', 'f16', 'q8_0', 'q4_0'].map(value => ({
      value, label: value || FK.t('settings.default'),
    }));
    const reasoning = ['', 'off', 'on'].map(value => ({
      value, label: FK.t('settings.' + (value || 'default')),
    }));
    return numbers + selectField({ label: FK.t('settings.kv_cache'), action: 'profileDraft',
      argument: 'kv_cache', value: fields.kv_cache || '', options: cache }) +
      selectField({ label: FK.t('settings.reasoning'), action: 'profileDraft',
        argument: 'reasoning', value: fields.reasoning || '', options: reasoning });
  }

  // Thinking switches are independent of the selected model's launch profile.
  function renderThinking(status) {
    const controls = EFFORT_LEVELS.map(level => `<label class="check">
      <input type="checkbox" data-act="settings.thinking" data-arg="${level}"${status.thinking?.[level] ? ' checked' : ''}${typeof status.thinking?.[level] === 'boolean' ? '' : ' disabled'}> ${FK.esc(level)}</label>`).join('');
    return `<fieldset><legend>${text('effort')}</legend><div class="btns">${controls}</div></fieldset>`;
  }

  // Model choices use file identifiers because profileSet and tune require that exact field.
  function renderParameters(state) {
    const model = selectedModel(state);
    const models = Array.isArray(state.models) ? state.models : [];
    const selector = selectField({ label: FK.t('settings.model'), action: 'model',
      value: model?.file, disabled: !model, options: models.map(entry => ({
        value: entry.file, label: entry.file,
      })) });
    return `<div class="form">${selector}<div class="grid2">${model ? renderProfileFields(model) : text('noModels')}</div>
      ${renderThinking(state.status || {})}<p class="fine">${text('parameterHelp')}</p>
      ${model ? `<div class="btns">${button('save', 'saveProfile')}${button('tune', 'tune')}</div>` : ''}</div>`;
  }

  // Avoid guessing host environment variables that never arrive in status messages.
  function renderProfileLanguage() {
    const unknown = label => selectField({ label: FK.t('settings.' + label),
      action: 'unavailable', disabled: true, options: [] });
    return `<div class="form"><div class="grid2">${unknown('profile')}${unknown('language')}</div><p class="desc">${text('profileHelp')}</p></div>`;
  }

  // Only fixes recognized by the existing panel can become buttons.
  function supportedFix(fix) {
    return typeof fix === 'string' && (fix.startsWith('apply-preset ') ||
      fix.startsWith('fix-model ') || ['start-server', 'download-llama'].includes(fix));
  }

  // Backend issue text explains configuration-specific failures without invented diagnoses.
  function renderIssues(preset) {
    if (!Array.isArray(preset?.issues)) return `<p class="desc">${text('unknown')}</p>`;
    if (!preset.issues.length) return `<p class="desc">${text('noIssues')}</p>`;
    return preset.issues.map(issue => `<div class="banner warn"><span>${FK.esc(issue.text)}</span>
      ${supportedFix(issue.fix) ? button('fix', 'fix', issue.fix) : ''}</div>`).join('');
  }

  // File identifiers are the host's allowlist, not arbitrary filesystem paths.
  function renderDiagnostics(status) {
    const router = status.router;
    const label = router ? FK.t('settings.' + (router.up ? 'routerUp' : 'routerDown'),
      router.port ?? FK.t('settings.unknown')) : FK.t('settings.unknown');
    const kind = router ? (router.up ? 'ok' : 'warn') : 'mute';
    const links = [['profiles', 'profiles.json'], ['orchestrator', 'orchestrator.yaml'],
      ['routerlog', 'router.log']].map(([file, name]) =>
      `<button class="lnk" data-act="settings.open" data-arg="${file}">${FK.esc(name)}</button>`).join(' · ');
    return `<div class="form"><div class="rstate">${FK.pill(kind, router?.up ? 'check' : 'x', label)}</div>
      <div class="btns">${button('direct', 'quick', 'router-direct')}${button('routerNormal', 'quick', 'router-normal')}</div>
      <p class="desc">${links}</p><p class="fine">${text('unavailableFiles')}</p>
      <h4>${text('issues')}</h4>${renderIssues(status.preset)}</div>`;
  }

  // Remember disclosures across host polling without relying on undocumented core state.
  function disclosure(name, title, content) {
    return `<details class="more" data-settings-disclosure="${name}"${expanded.has(name) ? ' open' : ''}><summary>${text(title)}</summary>${content}</details>`;
  }

  // Less frequent settings share the mockup's compact disclosure group.
  function renderRare(state) {
    return section('rare', disclosure('night', 'night', renderNight(state.status || {})) +
      disclosure('parameters', 'parameters', renderParameters(state)) +
      disclosure('profileLanguage', 'profileLanguage', renderProfileLanguage()) +
      disclosure('diagnostics', 'diagnostics', renderDiagnostics(state.status || {})));
  }

  // Screen entry point tolerates every payload being absent at first paint.
  function render(state) {
    return renderOrchestrator(state) + renderDelegation(state.status || {}) +
      renderFolder() + renderRare(state);
  }

  // Native toggle events do not pass through the core's click/change delegation.
  function after(root) {
    root.querySelectorAll('[data-settings-disclosure]').forEach(element => {
      element.addEventListener('toggle', () => {
        const name = element.dataset.settingsDisclosure;
        if (element.open) expanded.add(name);
        else expanded.delete(name);
      });
    });
  }

  // Host polling supplies the authoritative value after each requested change.
  function configure(action, fields) {
    FK.post({ type: 'config', action, ...fields });
  }

  // Checkbox actions also tolerate a core that delegates button-style switches.
  function isChecked(element, previous) {
    return element.type === 'checkbox' ? element.checked : !previous;
  }

  // Draft profile fields belong to a model file, never to an array index.
  function updateProfile(name, element) {
    const model = selectedModel(FK.state);
    if (!model) return;
    const fields = drafts.fields[model.file] || {};
    fields[name] = element.value;
    drafts.fields[model.file] = fields;
  }

  // Save only editable launch parameters; performance measurements are read-only data.
  function saveProfile() {
    const model = selectedModel(FK.state);
    if (!model) return FK.toast(FK.t('settings.chooseModel'));
    const values = { ...model, ...(drafts.fields[model.file] || {}) };
    const names = [...PROFILE_NUMBERS.map(([name]) => name), 'kv_cache', 'reasoning'];
    const fields = Object.fromEntries(names.map(name => [name, values[name] ?? '']));
    configure('profileSet', { model: model.file, fields: JSON.stringify(fields) });
  }

  // Invalid numeric input must never be replaced silently by the host defaults.
  function setNight(argument, element) {
    const night = FK.state.status?.night || {};
    const enabled = isChecked(element, night.enabled);
    const hours = Number(drafts.hours);
    const maximum = Number(drafts.max ?? night.max_continues ?? DEFAULT_NIGHT_CONTINUES);
    if (enabled && (!(hours > 0) || !Number.isInteger(maximum) || maximum < 1)) {
      FK.toast(FK.t('settings.invalidNight'));
      FK.render();
      return;
    }
    configure('nightSet', { enabled, hours, max: maximum });
  }

  // Send all levels because the legacy thinking message carries a complete comma list.
  function setThinking(level, element) {
    const thinking = { ...FK.state.status?.thinking };
    thinking[level] = isChecked(element, thinking[level]);
    FK.post({ type: 'thinking', levels: EFFORT_LEVELS.map(name =>
      name + '=' + Boolean(thinking[name])).join(',') });
  }

  // Repairs are explicit protocol mappings, never execution of backend-provided code.
  function fixIssue(fix) {
    if (fix.startsWith('apply-preset ')) return choosePreset(fix.slice('apply-preset '.length));
    if (fix.startsWith('fix-model ')) {
      const [, name, model] = fix.split(' ');
      configure('fixModel', { name, model });
    } else if (fix === 'download-llama') FK.post({ type: 'terminal', action: fix, model: '' });
    else if (fix === 'start-server') runModelAction('quick', fix);
  }

  // Long model work stays in the visible terminal and retains the host's confirmation.
  function runModelAction(type, action) {
    const model = selectedModel(FK.state);
    if (!model) return FK.toast(FK.t('settings.chooseModel'));
    FK.post({ type, action, model: model.file });
  }

  // A local confirmation sheet makes a reload consequence visible before posting.
  function choosePreset(name) {
    if (!['claude', 'external'].includes(name) || FK.state.busy) return;
    pendingPreset = name;
    FK.render();
  }

  /** Preserve the existing preset confirmation path for Claude and the router. */
  function setLead(vendor) {
    if (!LEAD_VENDORS.includes(vendor) || FK.state.busy) return;
    if (!CLI_LEAD_CEILINGS[vendor]) return choosePreset(vendor);
    if (!SHOW_CLI_LEADS) return;
    pendingPreset = '';
    FK.post({ type: 'lead', action: 'set', vendor });
  }

  /** Let the host enforce binary availability and repository sensitivity at launch. */
  function launchLead(vendor) {
    if (!SHOW_CLI_LEADS || !CLI_LEAD_CEILINGS[vendor] || FK.state.busy) return;
    FK.post({ type: 'lead', action: 'launch', vendor });
  }

  /** Toggle only the vendor's ForemanKit rules according to authoritative host status. */
  function changeLeadRules(vendor) {
    if (!SHOW_CLI_LEADS || !CLI_LEAD_CEILINGS[vendor] || FK.state.busy) return;
    const entry = (FK.state.lead?.vendors || []).find(item => item.id === vendor) || {};
    const mode = entry.rules_installed === true ? 'uninstall' : 'install';
    FK.post({ type: 'lead', action: 'rules', vendor, mode });
  }

  // The host remains responsible for the modal and actual reload decision.
  function applyPreset() {
    if (!pendingPreset || FK.state.busy) return;
    FK.post({ type: 'preset', name: pendingPreset });
    pendingPreset = '';
    FK.render();
  }

  // Cancel restores the backend's current selection without sending a change.
  function cancelPreset() {
    pendingPreset = '';
    FK.render();
  }

  // Selecting a model changes the form only, not the running local server.
  function chooseModel(argument, element) {
    drafts.model = element.value;
    FK.render();
  }

  // Retain edited run limits until the user applies the night switch.
  function updateNightDraft(name, element) {
    drafts[name] = element.value;
  }

  // Provider options originate in prices.escalation, preserving real tier aliases.
  function setEscalation(provider, element) {
    configure('escalationSet', { name: provider, model: element.value });
  }

  // Supervisors use value rather than name in the existing host message.
  function setSupervisor(value) {
    configure('supervisorSet', { value });
  }

  // Restrict file requests to identifiers supported by the current host.
  function openFile(file) {
    if (['profiles', 'orchestrator', 'routerlog'].includes(file)) FK.post({ type: 'open', file });
  }

  // Reloading quick actions already require a native host confirmation.
  function runQuick(action) {
    if (['router-direct', 'router-normal'].includes(action)) FK.post({ type: 'quick', action });
  }

  // Each category has its own registered action so no core routing extension is needed.
  function registerDelegation(name) {
    FK.actions['settings.delegation.' + name] = function changeDelegation(argument, element) {
      // The master and source switches all use the same host action and category field.
      const switches = FK.state.status?.delegation || {};
      const previous = name === 'all' ? delegationEnabled(switches) : switches[name];
      const enabled = isChecked(element, previous);
      configure('delegationSet', { name, enabled });
      FK.toast(FK.t('settings.changed'), {
        undo: () => restoreDelegation(switches, name),
      });
    };
  }

  // Restoring each source preserves the master switch's opt-in Antigravity behavior.
  function restoreDelegation(switches, name) {
    const names = name === 'all' ? DELEGATION_SOURCES : [name];
    names.forEach(source => {
      if (typeof switches[source] === 'boolean') {
        configure('delegationSet', { name: source, enabled: switches[source] });
      }
    });
  }

  // Tuning is a terminal action so the user can follow its progress.
  function tuneModel() {
    runModelAction('terminal', 'tune');
  }

  Object.assign(FK.actions, {
    'settings.lead.set': setLead, 'settings.lead.launch': launchLead,
    'settings.lead.rules': changeLeadRules,
    'settings.applyPreset': applyPreset,
    'settings.cancelPreset': cancelPreset, 'settings.escalation': setEscalation,
    'settings.supervisor': setSupervisor, 'settings.night': setNight,
    'settings.nightDraft': updateNightDraft, 'settings.model': chooseModel,
    'settings.profileDraft': updateProfile, 'settings.saveProfile': saveProfile,
    'settings.thinking': setThinking, 'settings.tune': tuneModel,
    'settings.open': openFile, 'settings.quick': runQuick, 'settings.fix': fixIssue,
  });
  ['all', ...DELEGATION_SOURCES].forEach(registerDelegation);
  FK.screens.settings = { render, after };
}
