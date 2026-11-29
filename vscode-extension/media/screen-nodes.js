// Render local and remote model servers, pairing, and manual registration.
// Keep host protocol details here so controls use the existing panel actions.
(() => {
  'use strict';
  const FK = window.FK;
  if (FK.screens.nodes) return;
  const DEFAULT_PRIORITY = 10;
  const SECOND_MS = 1000;
  const START_TIMEOUT_MS = 90 * SECOND_MS; // Milliseconds allowed for loading a model.
  const draft = {};
  let lastStartedModel = '';
  let startTimer;
  let isModelRequired = false;
  let countdownTimer;
  let isStarting = false;

  FK.addStrings({
    'nodes.local': 'Ten komputer', 'nodes.pairing': 'Parowanie',
    'nodes.lab': 'Laboratorium', 'nodes.unknown': 'Brak danych',
    'nodes.up': 'Serwer działa', 'nodes.down': 'Serwer nie odpowiada',
    'nodes.starting': 'Ładowanie modelu', 'nodes.model': 'Model',
    'nodes.start': 'Uruchom z wybranym modelem', 'nodes.stop': 'Zatrzymaj serwer',
    'nodes.startBusy': 'Uruchamianie serwera…',
    'nodes.startHint': 'Uruchamianie serwera… (do ok. minuty)',
    'nodes.doesNotFit': '(nie zmieści się w GPU)',
    'nodes.cannotStart': 'Model nie zmieści się w pamięci GPU. Wybierz mniejszy model.',
    'nodes.role': 'Rola serwera', 'nodes.orchestrator': 'Orkiestrator',
    'nodes.worker': 'Pracownik', 'nodes.both': 'Oba',
    'nodes.share': 'Udostępnij przy uruchomieniu',
    'nodes.think': 'Myślenie (thinking)',
    'nodes.thinkHelp': 'Wyłączone: szybciej i mniej tokenów, dobre do prostych zadań.',
    'nodes.slots': 'Liczba slotów (-np)',
    'nodes.slotsHelp': 'Tyle zapytań serwer obsłuży naraz; kontekst dzieli się po równo między sloty.',
    'nodes.slotsNow': 'Sloty: {0}, na slot {1} tokenów',
    'nodes.shareHelp': 'Wymaga klucza laboratorium. Bieżący stan udostępniania jest nieznany.',
    'nodes.host': 'Dodaj inny komputer', 'nodes.find': 'Dołącz ten komputer',
    'nodes.pairHelp': 'Parowanie przekazuje klucz bez kopiowania plików w tej samej sieci lokalnej.',
    'nodes.codeHelp': 'Na drugim komputerze wybierz Węzły › Dołącz ten komputer i wpisz kod.',
    'nodes.expires': 'Wygasa za {0} s', 'nodes.expired': 'Kod wygasł. Pokaż nowy kod.',
    'nodes.paired': 'Połączono z laboratorium', 'nodes.failed': 'Parowanie nie powiodło się.',
    'nodes.firewallOpen': 'Zapora: parowanie dostępne w sieciach prywatnych i publicznych tej podsieci',
    'nodes.firewallClosed': 'Zapora: parowanie niedostępne',
    'nodes.firewall': 'Otwórz zaporę (sieci prywatne i publiczne)',
    'nodes.firewallHelp': 'Windows poprosi o uprawnienia administratora.',
    'nodes.noHosts': 'Brak wyników. Pokaż kod na drugim komputerze i wyszukaj ponownie.',
    'nodes.code': 'Kod parowania', 'nodes.join': 'Dołącz do laboratorium',
    'nodes.replaceHelp': 'Jeśli komputer ma inny klucz, pojawi się potwierdzenie jego zastąpienia. Zmiana odłączy komputer od obecnego laboratorium.',
    'nodes.auto': 'Auto', 'nodes.on': 'Wł.', 'nodes.off': 'Wył.',
    'nodes.onHelp': 'Wymuszenie włączenia nie jest obsługiwane. Wybierz Auto.',
    'nodes.mode': 'Użycie węzła {0}', 'nodes.accept': 'Dane do',
    'nodes.priority': 'Priorytet', 'nodes.priorityHelp': '1 = najważniejszy',
    'nodes.speed': 'Szybkość', 'nodes.speedHelp': 'Backend nie udostępnia pomiaru szybkości.',
    'nodes.test': 'Testuj', 'nodes.edit': 'Edytuj', 'nodes.remove': 'Usuń',
    'nodes.target': 'Użyj jako orkiestratora', 'nodes.targetCurrent': 'Wybrany orkiestrator',
    'nodes.empty': 'Brak innych komputerów', 'nodes.emptyHelp': 'Dodaj komputer przez parowanie lub wpisz jego adres poniżej.',
    'nodes.manual': 'Dodaj lub edytuj węzeł ręcznie (adres URL)',
    'nodes.name': 'Nazwa', 'nodes.url': 'Adres URL', 'nodes.save': 'Zapisz',
    'nodes.key': 'Klucz', 'nodes.keySet': 'Klucz zapisany', 'nodes.keyMissing': 'Brak klucza',
    'nodes.keyHelp': 'Pusty klucz zachowuje zapisany. Każda sesja Kaggle ma nowy adres i klucz.',
    'nodes.kaggle': 'Kaggle', 'nodes.normal': 'normal', 'nodes.internal': 'internal',
    'nodes.private': 'private', 'nodes.choose': 'Wybierz model',
    'nodes.gpu': 'GPU: {0}% · VRAM: {1} / {2} MiB',
    'nodes.context': 'Kontekst: {0} tokenów', 'nodes.invalid': 'Sprawdź wymagane pola formularza.'
  });

  // Translate before escaping, including substituted backend values.
  function text(key, ...values) {
    return FK.esc(FK.t(`nodes.${key}`, ...values));
  }

  // All actions use the core's delegated event handling.
  function button(action, label, argument = '', disabled = false) {
    return `<button class="btn sec sm" data-act="nodes.${action}" data-arg="${FK.esc(argument)}"${disabled ? ' disabled' : ''}>${text(label)}</button>`;
  }

  // Inputs keep drafts across polling renders without storing credentials in host state.
  function field(name, label, options = {}) {
    const value = draft[name] ?? options.value ?? '';
    return `<label class="f">${text(label)}<input name="${name}" type="${options.type || 'text'}" value="${FK.esc(value)}" data-act="nodes.draft" data-arg="${name}" ${options.attributes || ''}></label>`;
  }

  // Select values come from a fixed protocol vocabulary or escaped model filenames.
  function select(name, label, choices, value) {
    return `<label class="f">${text(label)}<select name="${name}" data-act="nodes.draft" data-arg="${name}">${choices.map(([key, title]) => `<option value="${FK.esc(key)}"${key === (draft[name] ?? value) ? ' selected' : ''}>${FK.esc(title)}</option>`).join('')}</select></label>`;
  }

  // Unknown is distinct from a server explicitly reported down.
  function serverPill(server) {
    if (server.starting) return FK.pill('warn', 'clock', text('starting'));
    if (server.up === true) return FK.pill('ok', 'check', text('up'));
    if (server.up === false) return FK.pill('err', 'x', text('down'));
    return FK.pill('mute', 'help', text('unknown'));
  }

  // Only measured GPU values are shown; no synthetic history is drawn.
  function gpuDetails(gpu) {
    if (!gpu || !Number.isFinite(gpu.util)) return `<p class="desc">${text('unknown')}</p>`;
    return `${FK.meter(gpu.util, {label: 'GPU'})}<p class="desc num">${text('gpu', gpu.util, gpu.used, gpu.total)}</p>`;
  }

  // Role controls preserve the backend's three supported role values.
  function roleControls(role) {
    const choices = ['orchestrator', 'worker', 'both'];
    return `<fieldset><legend>${text('role')}</legend><div class="pseg">${choices.map(value => `<button aria-pressed="${role === value}" data-act="nodes.role" data-arg="${value}">${text(value)}</button>`).join('')}</div></fieldset>`;
  }

  // Sharing is a launch option, since status does not report the current bind address.
  function localCard(state) {
    const status = state.status || {};
    const server = status.server || {};
    const models = Array.isArray(state.models) ? state.models : [];
    const selectedModel = chooseModel(models, server.model);
    const choices = models.map(modelChoice);
    if (!selectedModel) choices.unshift(['', FK.t('nodes.choose')]);
    draft.model = selectedModel;
    return `<section class="sec"><h3 class="sec-h">${text('local')}</h3><div class="box rcard">
      <div class="rhead"><b>llama-server</b>${serverPill(server)}<span class="desc mono">${FK.esc(server.model || FK.t('nodes.unknown'))}</span></div>
      <p class="desc">${text('context', server.n_ctx ?? FK.t('nodes.unknown'))}</p>${slotsLine(server)}${gpuDetails(state.gpu)}
      <div class="form">${select('model', 'model', choices, selectedModel)}${field('slots', 'slots', {type: 'number', value: server.slots || 4, attributes: 'min="1" max="16" step="1" required'})}</div>
      <p class="desc">${text('slotsHelp')}</p>
      <div class="btns">${button('start', isStarting ? 'startBusy' : 'start', '', !!state.busy || isStarting)}${button('stop', 'stop', '', !!state.busy)}</div>${startFeedback()}
      ${roleControls(status.role)}<label class="swrow"><span>${text('share')}</span><input type="checkbox" name="share" data-act="nodes.draft" data-arg="share"${draft.share ? ' checked' : ''}></label>
      <p class="desc">${text('shareHelp')}</p>
      <label class="swrow"><span>${text('think')}</span><input type="checkbox" name="think" data-act="nodes.draft" data-arg="think"${draft.think === false ? '' : ' checked'}></label>
      <p class="desc">${text('thinkHelp')}</p>
      </div></section>`;
  }

  // Server names may omit the filename suffix and use a different word separator.
  function normalizeModelName(name) {
    return String(name || '').toLowerCase().replace(/_/g, '-');
  }

  // Preserve an explicit selection while preferring the owner's last launch on a fresh view.
  function chooseModel(models, serverModel) {
    const available = models.filter(model => model.file && model.fits !== false);
    const selected = models.find(model => model.file && model.file === draft.model);
    const remembered = available.find(model => model.file === lastStartedModel);
    const serverName = normalizeModelName(serverModel);
    const running = serverName && available.find(model =>
      normalizeModelName(model.file).includes(serverName));
    return (selected || remembered || running || available.find(model => model.tuned === true)
      || available[0])?.file || '';
  }

  // Keep launch feedback next to the controls, including across polling renders.
  function startFeedback() {
    if (isModelRequired && !draft.model) return `<p role="alert">${text('choose')}</p>`;
    if (isStarting) return `<p role="status">${text('startHint')}</p>`;
    return '';
  }

  // Enabled means Auto in this protocol; forced On has no backend action.
  function workerMode(worker) {
    return `<span class="tri" role="group" aria-label="${text('mode', worker.name)}">
      <button aria-pressed="${worker.enabled === true}" data-act="nodes.enable" data-arg="${FK.esc(worker.name)}">${text('auto')}</button>
      <button disabled title="${text('onHelp')}">${text('on')}</button>
      <button aria-pressed="${worker.enabled === false}" data-act="nodes.disable" data-arg="${FK.esc(worker.name)}">${text('off')}</button></span>`;
  }

  // Remote settings are editable only for panel-managed workers.
  function workerCard(worker, kaggle) {
    const name = FK.esc(worker.name);
    return `<div class="box rcard"><div class="rhead"><b>${name}</b>${workerMode(worker)}<span class="desc mono">${FK.esc(worker.url || '')}</span></div>
      <div class="rstate">${serverPill(worker)}${button('test', 'test', worker.name)}</div>
      <p class="desc">${FK.esc(worker.model || FK.t('nodes.unknown'))}</p>
      <dl class="kv"><div><dt>${text('accept')}</dt><dd>${FK.esc(worker.accept ?? FK.t('nodes.unknown'))}</dd></div>
      <div><dt>${text('priority')}</dt><dd>${FK.esc(worker.priority ?? FK.t('nodes.unknown'))} <span class="muted">${text('priorityHelp')}</span></dd></div>
      <div><dt>${text('speed')}</dt><dd>${text('unknown')}</dd></div></dl><p class="desc">${text('speedHelp')}</p>
      <div class="btns">
      ${worker.editable ? button('edit', 'edit', worker.name) + button('remove', 'remove', worker.name) : '<span class="desc">nodes.yaml</span>'}</div>
      ${worker.name === 'kaggle' ? kaggleForm(kaggle) : ''}</div>`;
  }

  // Secrets are never populated from backend data and are cleared after sending.
  function kaggleForm(kaggle = {}) {
    return `<div class="form" data-nodes-form="kaggle"><p class="desc">${text(kaggle.key_set ? 'keySet' : 'keyMissing')}</p>
      ${field('kaggleUrl', 'url', {type: 'url', value: kaggle.url, attributes: 'required'})}
      ${field('kaggleKey', 'key', {type: 'password', attributes: 'autocomplete="off"'})}
      <p class="desc">${text('keyHelp')}</p><div class="btns">${button('kaggleSave', 'save')}${button('kaggleTest', 'test')}</div></div>`;
  }

  // Extra workers can update sensitivity and priority through workerAdd as well as register.
  function manualForm() {
    const levels = ['normal', 'internal', 'private'].map(level => [level, FK.t(`nodes.${level}`)]);
    return `<details class="more box" data-nodes-manual${draft.editing ? ' open' : ''}><summary>${text('manual')}</summary><div class="form" data-nodes-form="worker">
      <div class="grid2">${field('name', 'name', {attributes: 'required pattern="[a-z0-9_-]{1,32}" maxlength="32"'})}
      ${field('url', 'url', {type: 'url', attributes: 'required'})}
      ${select('accept', 'accept', levels, 'internal')}${field('priority', 'priority', {type: 'number', value: DEFAULT_PRIORITY, attributes: 'required step="1"'})}</div>
      <div class="btns">${button('save', 'save')}</div></div></details>`;
  }

  // Pairing expiry is Unix time in seconds; the clock ticks without replacing form inputs.
  function remainingSeconds(expires) {
    return Math.max(0, Math.ceil(Number(expires) - Date.now() / SECOND_MS));
  }

  // Host errors remain visible rather than being mistaken for an empty search.
  function pairProgress(pair) {
    if (pair.state === 'waiting') return `<p class="desc">${text('codeHelp')}</p><div class="code6">${FK.esc(pair.code || '')}</div><p class="desc" data-nodes-countdown="${FK.esc(pair.expires || '')}"></p>`;
    if (pair.state === 'paired') return `<p role="status">${text('paired')} ${FK.esc(pair.peer?.name || '')}</p>`;
    if (pair.state === 'expired') return `<p role="status">${text('expired')}</p>`;
    if (pair.state === 'failed') return `<p role="alert">${FK.esc(pair.detail || FK.t('nodes.failed'))}</p>`;
    return '';
  }

  // Discovery rows retain the IP and port returned by the host, including non-default ports.
  function foundHost(host, index) {
    return `<div class="box" data-nodes-host data-ip="${FK.esc(host.ip)}" data-port="${FK.esc(host.port)}">
      <b>${FK.esc(host.name)}</b><p class="desc mono">${FK.esc(host.ip)}</p>
      ${field(`code${index}`, 'code', {attributes: 'required autocomplete="off"'})}
      ${button('join', 'join')}<p class="desc">${text('replaceHelp')}</p></div>`;
  }

  // Firewall scope comes from the existing handler, which opens both Windows network profiles.
  function pairingCard(state) {
    const pair = state.pair || {};
    const found = Array.isArray(pair) ? pair : pair.found;
    const firewall = state.firewall?.open;
    return `<section class="sec"><h3 class="sec-h">${text('pairing')}</h3><div class="box">
      ${FK.pill(firewall ? 'ok' : 'warn', firewall ? 'check' : 'warn', text(firewall === true ? 'firewallOpen' : firewall === false ? 'firewallClosed' : 'unknown'))}
      ${firewall === false ? button('pair', 'firewall', 'firewall') + `<p class="desc">${text('firewallHelp')}</p>` : ''}
      <div class="btns">${button('pair', 'host', 'host')}${button('pair', 'find', 'find')}</div><p class="desc">${text('pairHelp')}</p>
      ${pairProgress(pair)}${Array.isArray(found) ? found.map(foundHost).join('') || `<p class="desc">${text('noHosts')}</p>` : ''}
      ${pair.error ? `<p role="alert">${FK.esc(pair.error)}</p>` : ''}</div></section>`;
  }

  // Always keep Kaggle configuration inside a node card, even before it has an address.
  function render(state) {
    const workers = Array.isArray(state.workers) ? state.workers : [];
    const kaggle = state.status?.kaggle || {};
    const cards = workers.map(worker => workerCard(worker, kaggle)).join('');
    const empty = `<div class="box empty"><b>${text('empty')}</b><p>${text('emptyHelp')}</p></div>`;
    const extraKaggle = workers.some(worker => worker.name === 'kaggle') ? '' : `<div class="box rcard"><h4>${text('kaggle')}</h4>${kaggleForm(kaggle)}</div>`;
    return `${localCard(state)}${pairingCard(state)}<section class="sec span2"><h3 class="sec-h">${text('lab')}</h3>
      ${state.workers?.error ? `<p role="alert">${FK.esc(state.workers.error)}</p>` : ''}
      ${workers.length ? '' : empty}<div class="cards">${cards}${extraKaggle}</div>${manualForm()}</section>`;
  }

  // Countdown updates only its text node, leaving typed codes and password fields untouched.
  function after(root) {
    clearInterval(countdownTimer);
    rememberInputs(root);
    const countdown = root.querySelector('[data-nodes-countdown]');
    if (!countdown) return;
    const update = () => {
      if (!countdown.isConnected) return clearInterval(countdownTimer);
      const seconds = remainingSeconds(countdown.dataset.nodesCountdown);
      countdown.textContent = FK.t(`nodes.${seconds > 0 ? 'expires' : 'expired'}`, seconds);
      if (!seconds) clearInterval(countdownTimer);
    };
    update();
    countdownTimer = setInterval(update, SECOND_MS);
  }

  // Polls may arrive before blur emits change, so retain each keystroke locally.
  function rememberInputs(root) {
    root.querySelectorAll('input[data-act="nodes.draft"]').forEach(control => {
      control.addEventListener('input', () => {
        draft[control.name] = control.type === 'checkbox' ? control.checked : control.value;
      });
    });
    const manual = root.querySelector('[data-nodes-manual]');
    manual?.addEventListener('toggle', () => { draft.editing = manual.open; });
  }

  // Read adjacent controls at submission too, because change need not precede a delegated click.
  function values(element, selector) {
    const controls = element.closest(selector).querySelectorAll('input, select');
    return Object.fromEntries(Array.from(controls, control => [control.name, control.type === 'checkbox' ? control.checked : control.value.trim()]));
  }

  // Native validation explains the offending field before any host mutation is posted.
  function isValid(element) {
    const controls = element.closest('[data-nodes-form], [data-nodes-host]').querySelectorAll('input');
    return Array.from(controls).every(control => control.reportValidity());
  }

  // Config actions use the host's camelCase action names verbatim.
  function config(action, fields = {}) {
    FK.post({type: 'config', action, ...fields});
  }

  // Reuse the manual form for editing without changing read-only nodes.yaml entries.
  function editWorker(name) {
    const worker = (FK.state.workers || []).find(entry => entry.name === name);
    if (!worker?.editable) return;
    Object.assign(draft, {name: worker.name, url: worker.url, accept: worker.accept,
      priority: worker.priority ?? DEFAULT_PRIORITY, editing: true});
    FK.render();
  }

  // Join initially omits replace so the host alone detects conflicting keys and asks confirmation.
  function joinHost(argument, element) {
    if (!isValid(element)) return;
    const host = element.closest('[data-nodes-host]');
    const code = host.querySelector('input').value.trim();
    FK.post({type: 'pair', action: 'join', ip: host.dataset.ip,
      port: Number(host.dataset.port), code});
  }

  // Manual worker updates preserve fields outside those accepted by the backend.
  function saveWorker(argument, element) {
    if (!isValid(element)) return;
    const fields = values(element, '[data-nodes-form]');
    config('workerAdd', {...fields, priority: Number(fields.priority)});
  }

  // Clear the password from both DOM and draft immediately after posting it.
  function saveKaggle(argument, element) {
    if (!isValid(element)) return;
    const fields = values(element, '[data-nodes-form]');
    config('kaggleSet', {url: fields.kaggleUrl, key: fields.kaggleKey});
    delete draft.kaggleKey;
    element.closest('[data-nodes-form]').querySelector('[name="kaggleKey"]').value = '';
  }

  // The running server's slot count and the context window each slot gets (llama-server splits -c evenly).
  function slotsLine(server) {
    if (!server.slots || !server.n_ctx) return '';
    return `<p class="desc">${text('slotsNow', server.slots, Math.floor(server.n_ctx / server.slots))}</p>`;
  }

  // Starting with sharing applies the launch choice only when the server is restarted.
  function startServer(argument, element) {
    const fields = values(element, '.rcard');
    if (isStarting) return;
    if (!fields.model) {
      isModelRequired = true;
      FK.toast(FK.t('nodes.choose'));
      return FK.render(true);
    }
    const slotsInput = element.closest('.rcard').querySelector('[name="slots"]');
    if (slotsInput && !slotsInput.reportValidity()) return;
    const model = (FK.state.models || []).find(model => model.file === fields.model);
    if (model?.fits === false) return FK.toast(FK.t('nodes.cannotStart'));
    beginStarting(fields.model, element);
    FK.post({type: 'quick', action: 'start-server', model: fields.model, share: fields.share, think: fields.think !== false, slots: Number(fields.slots) || 4});
    FK.render(true);
  }

  // No persistence helper is exposed by FK, so remember launches for this panel's lifetime.
  function beginStarting(modelFile, element) {
    isModelRequired = false;
    lastStartedModel = modelFile;
    draft.model = modelFile;
    isStarting = true;
    startTimer = setTimeout(finishStarting, START_TIMEOUT_MS);
    element.textContent = FK.t('nodes.startBusy');
    element.disabled = true;
  }

  // Unknown GPU capacity remains selectable; only a measured refusal gets a warning.
  function modelChoice(model) {
    const warning = model.fits === false ? ` ${FK.t('nodes.doesNotFit')}` : '';
    return [model.file, model.file + warning];
  }

  // Host feedback belongs to the whole panel, even while another screen is open.
  function receiveMessage(event) {
    const message = event.data;
    if (message?.type === 'toast') FK.toast(message.text);
    if (message?.type !== 'status' || !isStarting) return;
    if (message.data?.server?.up !== true || message.data.server.starting) return;
    finishStarting();
  }

  // A missing success update must not leave the launch button disabled indefinitely.
  function finishStarting() {
    clearTimeout(startTimer);
    isStarting = false;
    // A focused form normally postpones polling renders, but must not retain the busy hint.
    FK.render(true);
  }

  Object.assign(FK.actions, {
    // Draft changes have no backend side effects.
    'nodes.draft': (name, element) => { draft[name] = element.type === 'checkbox' ? element.checked : element.value; },
    // Role updates immediately alter the server's routing role.
    'nodes.role': role => config('role', {role}),
    // Auto and Off map to the existing boolean worker switch.
    'nodes.enable': name => config('workerEnable', {name, enabled: true}),
    // Disabled workers remain registered for later use.
    'nodes.disable': name => config('workerEnable', {name, enabled: false}),
    // End-to-end tests report results through the host notification.
    'nodes.test': name => config('workerTest', {name}),
    // Removal is offered only for extra workers in the rendered cards.
    'nodes.remove': name => config('workerRemove', {name}),
    // The host uses "this" to select the local server.
    // Pairing host, discovery, and firewall keep their original actions.
    'nodes.pair': action => FK.post({type: 'pair', action}),
    // Stopping uses the same quick action as the legacy panel.
    'nodes.stop': () => FK.post({type: 'quick', action: 'stop-server'}),
    // Kaggle connectivity tests use the saved credentials.
    'nodes.kaggleTest': () => config('kaggleTest'),
    'nodes.edit': editWorker, 'nodes.join': joinHost, 'nodes.save': saveWorker,
    'nodes.kaggleSave': saveKaggle, 'nodes.start': startServer
  });
  FK.screens.nodes = {render, after};
  window.addEventListener('message', receiveMessage);
})();
