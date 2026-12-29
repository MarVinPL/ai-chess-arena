// Admin: propose limits to one phone (#912). The phone shows how they differ from its own
// and saves them only after "Zastosuj"; a limit left as "Bez zmian" is not part of the proposal.
(function () {
  'use strict';
  if (typeof window === 'undefined' || typeof fetch !== 'function' || !window.ArenaWorkerActions) return;
  var READ = { credentials: 'same-origin', cache: 'no-store' };
  var GB = 1e9;
  // key, label, unit, smallest, largest, text of "no own limit"; the ranges match worker_limit_proposals.py.
  var LIMITS = [
    ['ram_reserve_bytes', 'Rezerwa RAM', 'GB', 0, Number.MAX_SAFE_INTEGER, 'Domyślnie (0 GB)'],
    ['disk_reserve_bytes', 'Rezerwa dysku', 'GB', 0, Number.MAX_SAFE_INTEGER, 'Domyślnie (3 GB)'],
    ['max_execution_ram_bytes', 'Maksymalna pamięć wykonania', 'GB', 0, Number.MAX_SAFE_INTEGER, 'Bez limitu'],
    ['max_context_size', 'Maksymalny kontekst', 'tokenów', 1, 2147483647, 'Bez limitu'],
    ['max_threads', 'Maksymalna liczba wątków', '', 1, 2147483647, 'Bez limitu'],
    ['min_battery_percent', 'Minimalna bateria', '%', 0, 100, 'Bez limitu'],
    ['max_thermal_status', 'Maksymalny stan termiczny (0–6)', '', 0, 6, 'Bez limitu'],
    ['require_charging', 'Wymagane ładowanie', null, null, null, 'Bez limitu']
  ];
  var STATES = {
    applied: 'Zastosowane na telefonie', rejected: 'Odrzucone na telefonie', withdrawn: 'Wycofane'
  };
  var ERRORS = {
    invalid: 'Nieprawidłowe wartości limitów.',
    unknown_worker: 'Nie ma takiego Workera.',
    nothing_pending: 'Telefon już odpowiedział na tę propozycję.',
    unavailable: 'Serwer chwilowo nie może zapisać propozycji.'
  };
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
  function clock(seconds) { return new Date(seconds * 1000).toLocaleString('pl-PL'); }
  // Sizes travel in bytes and are shown in GB (10^9); nine decimals keep every byte.
  function shown(limit, item) {
    if (item.state !== 'configured') return limit[5];
    if (limit[2] === null) return item.value ? 'Tak' : 'Nie';
    var text = String(item.value);
    if (limit[2] === 'GB') {
      var digits = text.padStart(10, '0');
      var fraction = digits.slice(-9).replace(/0+$/, '');
      text = digits.slice(0, -9) + (fraction ? ',' + fraction : '');
    }
    return limit[2] ? text + ' ' + limit[2] : text;
  }
  // Same rounding-free reading as on the phone: "1,5" GB, otherwise a whole number.
  function typed(limit, raw) {
    var value = NaN;
    if (limit[2] === 'GB') {
      var parts = /^(0|[1-9][0-9]*)(?:[.,]([0-9]{1,9}))?$/.exec(raw);
      if (parts) value = Number(parts[1]) * GB + Number((parts[2] || '').padEnd(9, '0'));
    } else if (/^(0|[1-9][0-9]*)$/.test(raw)) value = Number(raw);
    return Number.isSafeInteger(value) && value >= limit[3] && value <= limit[4] ? value : null;
  }

  function build() {
    var state = el('p', { id: 'worker-limits-state' });
    var list = el('ul', { id: 'worker-limits-list', 'class': 'worker-command-history' });
    var status = el('p', { id: 'worker-limits-status', role: 'status', 'aria-live': 'polite' });
    var withdraw = el('button', { type: 'button', 'class': 'secondary', text: 'Wycofaj propozycję' });
    withdraw.hidden = true;
    var fields = LIMITS.map(function (limit) {
      var id = 'worker-limit-' + limit[0];
      var choice = el('select', { id: id }, [['', 'Bez zmian'], ['none', limit[5]]]
        .concat(limit[2] === null ? [['true', 'Tak'], ['false', 'Nie']] : [['value', 'Własna wartość']])
        .map(function (item) { return el('option', { value: item[0], text: item[1] }); }));
      var children = [el('label', { 'for': id, text: limit[1] }), choice];
      var input = null;
      if (limit[2] !== null) {
        input = el('input', { id: id + '-value', type: 'text', maxlength: '17', autocomplete: 'off',
          inputmode: limit[2] === 'GB' ? 'decimal' : 'numeric',
          'aria-label': limit[1] + (limit[2] ? ', ' + limit[2] : '') + ', wartość',
          placeholder: limit[2] === 'GB' ? 'GB, np. 1,5' : limit[2] || 'liczba' });
        input.addEventListener('input', function () { input.removeAttribute('aria-invalid'); });
        children.push(input);
      }
      function toggle() { if (input) { input.hidden = choice.value !== 'value'; input.removeAttribute('aria-invalid'); } }
      choice.addEventListener('change', function () { toggle(); if (input && !input.hidden) input.focus(); });
      toggle();
      return { limit: limit, choice: choice, input: input, toggle: toggle, node: el('div', { 'class': 'worker-admin-field' }, children) };
    });
    var submit = el('button', { type: 'submit', text: 'Wyślij propozycję' });
    var form = el('form', { id: 'worker-limits-form', 'class': 'worker-admin-form', novalidate: 'novalidate' },
      fields.map(function (field) { return field.node; }).concat([submit]));
    var block = el('div', {}, [
      el('h3', { text: 'Limity' }),
      el('p', { text: 'To propozycja: telefon z Androidem pokaże różnice, a zapisze limity dopiero po „Zastosuj” w zakładce Limity. Limity z „Bez zmian” zostają takie, jakie są na telefonie.' }),
      state, list, withdraw, form, status
    ]);

    function read() {
      var limits = {};
      fields.forEach(function (field) {
        var choice = field.choice.value;
        if (!choice) return;
        if (choice === 'none') { limits[field.limit[0]] = { state: 'not_configured' }; return; }
        var value = field.input ? typed(field.limit, field.input.value.trim()) : choice === 'true';
        if (value === null) {
          field.input.setAttribute('aria-invalid', 'true');
          field.input.focus();
          throw new Error('Nieprawidłowa wartość: ' + field.limit[1] + '.');
        }
        limits[field.limit[0]] = { state: 'configured', value: value };
      });
      if (!Object.keys(limits).length) throw new Error('Wybierz co najmniej jeden limit do zmiany.');
      return limits;
    }
    function render(item) {
      list.textContent = '';
      withdraw.hidden = !item || item.state !== 'pending';
      if (!item) { state.textContent = 'Nie wysłano jeszcze żadnej propozycji.'; return; }
      state.textContent = 'Ostatnia propozycja z ' + clock(item.created_at) + ' (' + item.actor + '): '
        + (item.state !== 'pending' ? (STATES[item.state] || 'stan nieznany') + ' ' + clock(item.finished_at) + '.'
          : item.delivered_at ? 'telefon odebrał ją ' + clock(item.delivered_at) + ' i czeka na „Zastosuj”.'
            : 'czeka, aż telefon ją odbierze. Otwórz Workera na telefonie; starsza wersja aplikacji jej nie pokaże.');
      LIMITS.forEach(function (limit) {
        var value = item.limits[limit[0]];
        if (value) list.appendChild(el('li', { text: limit[1] + ': ' + shown(limit, value) }));
      });
    }
    function load() {
      var asked = worker;
      window.clearTimeout(timer);
      if (!asked) return;
      fetch('/api/remote-workers/limit-proposals', READ).then(function (response) {
        if (!response.ok) throw new Error('read');
        return response.json();
      }).then(function (data) {
        if (worker === asked) render(data.proposals.filter(function (item) { return item.worker_id === asked; })[0]);
      }).catch(function () {
        if (worker === asked) state.textContent = 'Nie udało się odczytać stanu propozycji.';
      }).then(function () {
        if (worker !== asked) return;
        window.clearTimeout(timer);
        timer = window.setTimeout(load, 5000);
      });
    }
    function post(path, payload, done) {
      var asked = worker;
      submit.disabled = withdraw.disabled = true;
      status.textContent = 'Wysyłam…';
      fetch(path, {
        method: 'POST', credentials: 'same-origin', cache: 'no-store',
        headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload)
      }).then(function (response) {
        return response.json().catch(function () { return {}; }).then(function (body) { return { ok: response.ok && body.ok, body: body }; });
      }, function () { return { ok: false, body: {} }; }).then(function (reply) {
        submit.disabled = withdraw.disabled = false;
        if (worker !== asked) return;
        status.textContent = reply.ok ? done : (ERRORS[reply.body && reply.body.reason_code] || 'Nie udało się zapisać propozycji.');
        load();
      });
    }
    form.addEventListener('submit', function (event) {
      event.preventDefault();
      var limits;
      try { limits = read(); } catch (error) { status.textContent = error.message; return; }
      post('/api/admin/worker-limits/propose', { worker_id: worker, limits: limits }, 'Wysłano propozycję. Teraz „Zastosuj” na telefonie.');
    });
    withdraw.addEventListener('click', function () {
      post('/api/admin/worker-limits/withdraw', { worker_id: worker }, 'Wycofano propozycję.');
    });
    function clear() {
      worker = null;
      window.clearTimeout(timer);
      state.textContent = ''; list.textContent = ''; withdraw.hidden = true;
      fields.forEach(function (field) { field.choice.value = ''; field.toggle(); });
    }
    window.ArenaWorkerActions.register('limits', 'Limity', block, [], clear,
      function (workerId) { worker = workerId; load(); });
  }

  fetch('/api/auth/status', READ)
    .then(function (response) { return response.ok ? response.json() : {}; })
    .then(function (data) { if (data && data.authenticated && data.role === 'ADMIN') build(); }, function () { /* no buttons */ });
})();
