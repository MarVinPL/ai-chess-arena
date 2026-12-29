// Admin: send one command from a closed list to the Worker app (Start, Stop, connection check,
// model download and removal) and switch Claude's access to it on or off.
// The phone collects it itself, only while "Pozwól sterować z panelu" is on, and may refuse.
(function () {
  'use strict';
  if (typeof window === 'undefined' || typeof fetch !== 'function' || !window.ArenaWorkerActions) return;
  var READ = { credentials: 'same-origin', cache: 'no-store' };
  var KINDS = { connect: 'Sprawdź połączenie', start: 'Start', stop: 'Stop po ruchu', update: 'Aktualizuj aplikację', compare: 'Porównaj', compare_pause: 'Wstrzymaj porównanie', nord_download: 'Pobierz Qwen4 (24 GB)', nord_remove: 'Usuń Qwen4', monitoring_on: 'Włącz pomiary', monitoring_off: 'Wyłącz pomiary', speed: 'Zmierz szybkość', speed_stop: 'Zatrzymaj pomiar', open: 'Otwórz aplikację' };
  var NAMES = { connect: KINDS.connect, start: KINDS.start, stop: KINDS.stop, download: 'Pobierz model', remove: 'Usuń model', update: KINDS.update, compare: KINDS.compare, compare_pause: KINDS.compare_pause, compare_model: 'Porównaj model', nord_download: 'Pobierz Qwen4', nord_remove: KINDS.nord_remove, monitoring_on: KINDS.monitoring_on, monitoring_off: KINDS.monitoring_off, speed: KINDS.speed, speed_stop: KINDS.speed_stop, open: KINDS.open };
  var STATES = {
    queued: 'Czeka, aż telefon odbierze', delivered: 'Telefon odebrał, wykonuje', done: 'Wykonane',
    refused: 'Telefon odmówił', expired: 'Wygasło bez odpowiedzi', replaced: 'Zastąpione nowszym poleceniem'
  };
  var REASONS = {
    stopped_on_phone: 'na telefonie kliknięto Stop albo wyłączono zgodę; po Stopie wyślij Start jeszcze raz',
    not_connected: 'telefon nie ma sprawdzonego połączenia z Areną',
    busy: 'telefon jest zajęty (pobieranie, porównanie silników)',
    unsupported: 'ta aplikacja nie umie wykonać polecenia',
    failed: 'polecenie się nie udało',
    no_wifi: 'telefon nie jest na Wi-Fi',
    up_to_date: 'telefon ma już najnowszą wersję',
    switched_off: 'sterowanie z panelu wyłączono na telefonie'
  };
  var ERRORS = {
    disabled: 'Polecenia są wyłączone na serwerze.',
    unsupported: 'Ta aplikacja nie zgłosiła jeszcze obsługi poleceń. Zaktualizuj Workera i otwórz go na telefonie.',
    not_allowed: 'Na telefonie włącz „Pozwól sterować z panelu” (zakładka Połącz).',
    pending: 'Poprzednie polecenie jeszcze czeka. Możesz wysłać Stop.',
    model: 'Tego modelu telefon nie może teraz pobrać.',
    invalid: 'Nieprawidłowe polecenie.',
    unavailable: 'Serwer chwilowo nie może zapisać polecenia.'
  };
  // The verified Qwen4 pack in a phone's list of downloaded models (android_nord_pack.rs).
  var NORD_PACK = '73a5284f34e6f3babcb0217f98207ec32ed93526c421a05b30faeeadb5cb20ef';
  var worker = null;
  var timer = null;

  function el(tag, props, children) {
    var node = document.createElement(tag);
    Object.keys(props || {}).forEach(function (key) {
      if (key === 'text') node.textContent = props[key];
      else node.setAttribute(key, props[key]);
    });
    (children || []).forEach(function (child) { node.appendChild(child); });
    return node;
  }
  function clock(seconds) { return new Date(seconds * 1000).toLocaleTimeString('pl-PL'); }
  function describe(item) {
    var text = clock(item.created_at) + ' · ' + (NAMES[item.kind] || 'Polecenie') + (item.actor === 'claude' ? ' (Claude)' : item.actor === 'sync' ? ' (automat)' : '') + ': ' + (item.kind === 'update' && item.state === 'done' ? 'Pobrane, potwierdź instalację na telefonie (okno Androida albo powiadomienie)'
      : item.kind === 'nord_download' && item.state === 'done' ? 'Pobieranie ruszyło (postęp widać na telefonie)'
      : item.kind === 'monitoring_on' && item.state === 'done' ? 'Pomiary włączone (Arena dostaje je tylko przy włączonym udostępnianiu na telefonie)'
      : item.kind === 'speed' && item.state === 'done' ? 'Pomiar ruszył, wynik pojawi się w „Szybkość modelu”'
      : STATES[item.state] || 'Stan nieznany');
    return item.reason ? text + ' (' + (REASONS[item.reason] || 'powód nieznany') + (item.detail ? ': ' + item.detail : '') + ')'
      : item.state === 'queued' && item.push ? text + (item.push === 'sent' ? ' (powiadomienie wysłane)' : ' (powiadomienie nie wyszło)') : text;
  }

  function describeRun(run, live) {
    var name = run.name === 'nord-r13' ? 'nord · Qwen4-35B'
      : run.name.indexOf('llama-') === 0 ? 'llama.cpp · ' + (run.model || 'model ' + run.name.slice(6, 14)) : run.name;
    if (run.done === undefined) return name + ': zapis wyników jest uszkodzony';
    function number(value, digits) { return value === null ? '—' : value.toFixed(digits).replace('.', ','); }
    function pawns(cp) { return number(cp === null ? null : cp / 100, 2); }
    return name + ': ' + run.done + '/' + run.total + (live && live.name === run.name ? ' (trwa)' : '')
      + ' · legalne ' + run.accepted + ' · dobre ' + run.good + ' · błędy ' + run.blunders
      + ' · średnia strata ' + pawns(run.mean_loss) + ' pionka (losowy ruch ' + pawns(run.random_loss) + ')'
      + ' · mediana ' + number(run.median_seconds, 1) + ' s';
  }

  function speedLines(report) {
    if (!report) return ['Telefon nie przysłał jeszcze wyniku.'];
    function number(value, scale) { return value === null ? '—' : (value / scale).toFixed(1).replace('.', ','); }
    var lines = report.live === null ? [] : ['Pomiar trwa (stan z ' + clock(report.seen_at) + ').'];
    if (report.error) lines.push('Ostatni pomiar się nie udał: ' + report.error);
    var run = report.run;
    if (!run) return lines.length ? lines : ['Na telefonie nie ma jeszcze wyniku.'];
    var outcome = { stopped: ' · pomiar zatrzymany', timed_out: ' · przerwany limitem czasu', failed: ' · przerwany błędem' }[run.outcome] || '';
    lines.push((run.model || 'Model ' + run.model_sha) + ' · ' + new Date(run.observed * 1000).toLocaleString('pl-PL') + outcome);
    lines.push(run.repeats ? 'Czas ruchu ' + number(run.move_ms, 1000) + ' s · czytanie pozycji ' + number(run.prompt_tps, 1)
      + ' tok./s · pisanie ' + number(run.decode_tps, 1) + ' tok./s · ładowanie ' + number(run.load_ms, 1000) + ' s'
      : 'Za mało powtórzeń, aby podać wynik.');
    return lines;
  }

  function build() {
    var phone = el('p', { id: 'worker-command-phone' });
    var status = el('p', { id: 'worker-command-status', role: 'status', 'aria-live': 'polite' });
    var history = el('ul', { id: 'worker-command-history', 'class': 'worker-command-history' });
    var buttons = Object.keys(KINDS).map(function (kind) {
      var button = el('button', { type: 'button', 'data-command': kind, text: KINDS[kind] });
      if (kind !== 'start') button.className = 'secondary';
      button.addEventListener('click', function () {
        if (kind === 'nord_remove' && !window.confirm('Usunąć z telefonu cały pakiet Qwen4 (ok. 24 GB)? Ponowne pobranie trwa długo.')) return;
        send(kind);
      });
      return button;
    });
    var models = el('ul', { id: 'worker-command-models', 'class': 'worker-command-history' });
    var comparison = el('ul', { id: 'worker-command-comparison', 'class': 'worker-command-history' });
    var speed = el('ul', { id: 'worker-command-speed', 'class': 'worker-command-history' });
    var agent = el('input', { type: 'checkbox', id: 'worker-command-agent' });
    agent.addEventListener('change', function () {
      var asked = worker, on = agent.checked;
      agent.disabled = true;
      post('/api/admin/worker-commands/agent', { worker_id: asked, allowed: on }).then(function (reply) {
        if (worker !== asked) return;
        status.textContent = reply.ok ? (on ? 'Claude może teraz wysyłać polecenia do tej aplikacji.' : 'Dostęp Claude’a wyłączony.')
          : (ERRORS[reply.body && reply.body.reason_code] || 'Nie udało się zapisać ustawienia.');
        load();
      });
    });
    var block = el('div', {}, [
      el('h3', { text: 'Steruj aplikacją' }), phone,
      el('div', { 'class': 'worker-command-buttons' }, buttons),
      el('h4', { text: 'Modele na telefonie' }), models,
      el('h4', { text: 'Szybkość modelu' }), speed,
      el('h4', { text: 'Porównanie silników' }), comparison,
      el('label', {}, [agent, el('span', { text: ' Pozwól Claude’owi wysyłać polecenia do tej aplikacji' })]),
      status, history
    ]);
    var shown = null;
    var cleanup = null;

    function size(bytes) { return (bytes / 1048576).toFixed(0) + ' MB'; }
    // Rebuilt only on change, so a poll never swaps a button under the finger.
    function renderModels(entry, catalog) {
      var state = JSON.stringify([entry && entry.allowed, entry && entry.models, entry && entry.unused, entry && entry.llama_enabled, catalog]);
      if (state === shown) return;
      shown = state;
      models.textContent = '';
      if (!entry || !entry.models) {
        models.appendChild(el('li', { text: 'Ta aplikacja nie zgłasza jeszcze modeli. Potrzebna nowsza wersja.' }));
        return;
      }
      if (entry.llama_enabled === false) {
        models.appendChild(el('li', { text: 'llama.cpp jest wyłączony na telefonie, więc modele GGUF nie zagrają. '
          + 'Włącz go w aplikacji, w sekcji Silniki.' }));
      }
      var known = {};
      known[NORD_PACK] = true;
      if (entry.models.indexOf(NORD_PACK) >= 0) {
        models.appendChild(el('li', { text: 'Qwen4-35B (nord) · ok. 24 GB · na telefonie' }));
      }
      function row(text, label, kind, extra) {
        var button = el('button', { type: 'button', 'class': 'secondary', text: label });
        button.disabled = !entry.allowed;
        button.addEventListener('click', function () { send(kind, extra); });
        models.appendChild(el('li', {}, [el('span', { text: text + ' ' }), button]));
      }
      (catalog || []).forEach(function (model) {
        var here = entry.models.indexOf(model.sha256) >= 0;
        known[model.sha256] = true;
        var text = String(model.name).split(' [')[0].split('/').pop() + ' · ' + size(model.size_bytes)
          + (here ? ' · na telefonie' : '');
        if (here) row(text, 'Usuń', 'remove', { sha256: model.sha256 });
        else row(text, 'Pobierz', 'download', { model_id: model.model_id, version_id: model.version_id });
      });
      entry.models.filter(function (sha) { return !known[sha]; }).forEach(function (sha) {
        row('Plik spoza listy (' + sha.slice(0, 8) + '…)', 'Usuń', 'remove', { sha256: sha });
      });
      var unused = entry.unused || [];
      if (!unused.length) return;
      var all = el('button', { type: 'button', 'class': 'secondary', text: 'Usuń nieużywane (' + unused.length + ')' });
      all.disabled = !entry.allowed;
      all.addEventListener('click', function () {
        if (!window.confirm('Usunąć z telefonu ' + unused.length + ' plik(i), których nie ma żaden otwarty turniej? '
          + 'Ponowne pobranie wymaga Wi-Fi.')) return;
        cleanup = { worker: worker, left: unused.slice(), sent: null };
        removeNext(entry);
      });
      models.appendChild(el('li', {}, [all]));
    }

    // One removal at a time: the next one only after the phone reported the last.
    function removeNext(entry) {
      if (!cleanup || cleanup.worker !== worker || !entry) return;
      var last = (entry.commands || [])[0];
      if (cleanup.sent) {
        if (!last || last.command_id !== cleanup.sent) return;
        if (last.state === 'queued' || last.state === 'delivered') return;
        if (last.state !== 'done') { cleanup = null; status.textContent = 'Przerwano usuwanie. Powód jest w historii niżej.'; return; }
        cleanup.sent = null;
      }
      var digest = cleanup.left.shift();
      if (!digest) { cleanup = null; status.textContent = 'Usunięto nieużywane modele.'; return; }
      var current = cleanup;
      current.sent = 'waiting';
      send('remove', { sha256: digest }, function (body) {
        if (cleanup !== current) return;
        if (body) current.sent = body.command_id; else cleanup = null;
      });
    }

    function renderComparison(report) {
      comparison.textContent = '';
      var runs = report ? report.runs : [];
      if (!runs.length) comparison.appendChild(el('li', { text: report ? 'Na telefonie nie ma jeszcze wyników.' : 'Telefon nie przysłał jeszcze wyników.' }));
      runs.forEach(function (run) { comparison.appendChild(el('li', { text: describeRun(run, report.live) })); });
      if (runs.length) comparison.appendChild(el('li', { text: 'Stan z ' + clock(report.seen_at) + '.' }));
    }

    function renderSpeed(report) {
      speed.textContent = '';
      speedLines(report).forEach(function (line) { speed.appendChild(el('li', { text: line })); });
    }

    function enable(on) { buttons.forEach(function (button) { button.disabled = !on; }); }
    function render(data) {
      var entry = (data.workers || []).filter(function (item) { return item.worker_id === worker; })[0];
      history.textContent = '';
      renderModels(entry, data.catalog);
      removeNext(entry);
      renderComparison(entry && entry.comparison);
      renderSpeed(entry && entry.speed);
      agent.checked = !!(entry && entry.agent);
      agent.disabled = !entry || !data.enabled;
      if (!data.enabled) { phone.textContent = ERRORS.disabled; enable(false); return; }
      if (!entry) { phone.textContent = ERRORS.unsupported; enable(false); return; }
      enable(entry.allowed);
      phone.textContent = !entry.allowed ? ERRORS.not_allowed
        : entry.listening ? 'Telefon słucha poleceń.'
          : 'Telefon teraz nie odbiera poleceń (ostatnio ' + clock(entry.seen_at) + '). '
            + (entry.push ? 'Na każde polecenie poza Stop dostanie powiadomienie, którego trzeba dotknąć w ciągu 10 minut.' : 'Polecenie poczeka do 10 minut.');
      entry.commands.forEach(function (item) { history.appendChild(el('li', { text: describe(item) })); });
    }
    function load() {
      var asked = worker;
      window.clearTimeout(timer);
      if (!asked) return;
      fetch('/api/remote-workers/commands', READ).then(function (response) {
        if (!response.ok) throw new Error('read');
        return response.json();
      }).then(function (data) { if (worker === asked) render(data); }, function () {
        if (worker === asked) phone.textContent = 'Nie udało się odczytać stanu poleceń.';
      }).then(function () {
        if (worker !== asked) return;
        window.clearTimeout(timer);
        timer = window.setTimeout(load, 3000);
      });
    }
    function post(path, payload) {
      return fetch(path, {
        method: 'POST', credentials: 'same-origin', cache: 'no-store',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      }).then(function (response) {
        return response.json().catch(function () { return {}; }).then(function (body) { return { ok: response.ok && body.ok, body: body }; });
      }, function () { return { ok: false, body: {} }; });
    }
    function send(kind, extra, sent) {
      var asked = worker;
      var payload = { worker_id: asked, kind: kind };
      Object.keys(extra || {}).forEach(function (key) { payload[key] = extra[key]; });
      enable(false);
      status.textContent = 'Wysyłam…';
      post('/api/admin/worker-commands/send', payload).then(function (reply) {
        if (worker !== asked) return;
        status.textContent = reply.ok ? 'Wysłano: ' + NAMES[kind] + '.'
          : (ERRORS[reply.body && reply.body.reason_code] || 'Nie udało się wysłać polecenia.');
        if (sent) sent(reply.ok ? reply.body : null);
        load();
      });
    }
    window.ArenaWorkerActions.register('command', 'Steruj aplikacją', block, [],
      function () { worker = null; window.clearTimeout(timer); history.textContent = ''; phone.textContent = ''; models.textContent = ''; comparison.textContent = ''; speed.textContent = ''; shown = null; },
      function (workerId) { worker = workerId; enable(false); load(); });
  }

  fetch('/api/auth/status', READ)
    .then(function (response) { return response.ok ? response.json() : {}; })
    .then(function (data) { if (data && data.authenticated && data.role === 'ADMIN') build(); }, function () { /* no buttons */ });
})();
