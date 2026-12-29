// Accounts and roles of the panel (#692), Admin only. The server decides everything;
// this page only sends one change at a time together with the Admin's own password.
// Passwords live in the form fields until the dialog closes and are never stored.
(function () {
  'use strict';
  var list = document.getElementById('accounts-list');
  if (!list) return;
  var state = document.getElementById('accounts-state');
  var add = document.getElementById('account-add');
  var ROLES = [['VIEWER', 'Obserwator'], ['OPERATOR', 'Operator'], ['ADMIN', 'Administrator']];
  var ROLE_NAME = {};
  ROLES.forEach(function (role) { ROLE_NAME[role[0]] = role[1]; });
  var MIN_PASSWORD = 16;
  var REASONS = {
    disabled: 'Zarządzanie kontami jest wyłączone na serwerze.',
    invalid: 'Nieprawidłowe dane. Login: 1–128 znaków, małe litery, cyfry, kropka, _ i -.',
    weak_password: 'Nowe hasło musi mieć co najmniej ' + MIN_PASSWORD + ' znaków.',
    unauthorized: 'Twoje hasło jest nieprawidłowe albo sesja wygasła. Nic nie zmieniono.',
    exists: 'Konto o tym loginie już istnieje.',
    limit: 'Osiągnięto limit kont.',
    not_found: 'Tego konta już nie ma. Odśwież listę.',
    'protected': 'Konta arena nie można zmienić z panelu.',
    conflict: 'Ktoś zmienił to konto w międzyczasie. Odśwież listę i spróbuj ponownie.',
    unchanged: 'Konto ma już takie ustawienie.',
    unavailable: 'Serwer chwilowo nie może zapisać zmiany. Spróbuj za chwilę.'
  };
  var dialog = null;

  function el(tag, props, children) {
    var node = document.createElement(tag);
    Object.keys(props || {}).forEach(function (key) {
      if (key === 'text') node.textContent = props[key];
      else node.setAttribute(key, props[key]);
    });
    (children || []).forEach(function (child) { node.appendChild(child); });
    return node;
  }
  function reason(body) {
    var code = body && body.reason_code;
    return Object.prototype.hasOwnProperty.call(REASONS, code || '') ? REASONS[code]
      : 'Nie udało się wykonać zmiany. Zaloguj się ponownie i spróbuj jeszcze raz.';
  }
  function send(action, payload) {
    return fetch('/api/admin/users/' + action, {
      method: 'POST', credentials: 'same-origin', cache: 'no-store',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload)
    }).then(function (response) {
      return response.json().catch(function () { return {}; }).then(function (body) {
        return { ok: response.ok && body.ok === true, body: body };
      });
    }, function () { return { ok: false, body: { reason_code: 'unavailable' } }; });
  }
  function field(id, label, input) {
    input.id = id;
    return el('div', { 'class': 'worker-admin-field' }, [el('label', { 'for': id, text: label }), input]);
  }
  function roleSelect(selected) {
    var select = el('select', {});
    ROLES.forEach(function (role) {
      var option = el('option', { value: role[0], text: role[1] });
      option.selected = role[0] === selected;
      select.appendChild(option);
    });
    return select;
  }
  function newPassword() {
    return el('input', { type: 'password', autocomplete: 'new-password', required: 'required',
      minlength: String(MIN_PASSWORD), maxlength: '1024' });
  }

  // One form for every change. ``fields`` are [id, label, input, read()] rows.
  function open(options) {
    if (dialog) dialog.close();
    var box = dialog = el('dialog', { 'class': 'worker-action-dialog', 'aria-labelledby': 'account-dialog-title' });
    var status = el('p', { id: 'account-dialog-status', role: 'status', 'aria-live': 'polite' });
    var own = el('input', { type: 'password', autocomplete: 'current-password', required: 'required', maxlength: '1024' });
    var submit = el('button', { type: 'submit', text: options.submit });
    if (options.danger) submit.className = 'stop';
    var form = el('form', { 'class': 'worker-admin-form' });
    options.fields.forEach(function (row) { form.appendChild(field(row[0], row[1], row[2])); });
    var passwords = options.fields.filter(function (row) { return row[2].type === 'password'; })
      .map(function (row) { return row[2]; });
    if (passwords.length) {
      var show = el('input', { type: 'checkbox', id: 'account-show-password' });
      show.addEventListener('change', function () {
        passwords.forEach(function (input) { input.type = show.checked ? 'text' : 'password'; });
      });
      form.appendChild(el('label', { 'for': 'account-show-password' }, [show, document.createTextNode(' Pokaż nowe hasło')]));
    }
    form.appendChild(field('account-own-password', 'Twoje hasło (potwierdzenie)', own));
    form.appendChild(submit);
    form.appendChild(status);
    form.addEventListener('submit', function (event) {
      event.preventDefault();
      if (submit.disabled) return;
      submit.disabled = true;
      status.textContent = 'Zapisuję…';
      var payload = Object.assign({ step_up_password: own.value }, options.base);
      options.fields.forEach(function (row) { payload[row[3]] = row[2].value; });
      send(options.action, payload).then(function (result) {
        own.value = '';
        if (!result.ok) {
          submit.disabled = false;
          status.textContent = reason(result.body);
          return;
        }
        box.close();
        load(options.done);
      });
    });
    var close = el('button', { type: 'button', 'class': 'secondary worker-action-close', 'aria-label': 'Zamknij', text: '✕' });
    close.addEventListener('click', function () { box.close(); });
    box.append(close, el('h2', { id: 'account-dialog-title', text: options.title }));
    if (options.note) box.appendChild(el('p', { text: options.note }));
    box.appendChild(form);
    box.addEventListener('close', function () { box.remove(); if (dialog === box) dialog = null; });
    document.body.appendChild(box);
    box.showModal();
  }

  function actionButton(label, name, handler, danger) {
    var button = el('button', { type: 'button', 'class': danger ? 'stop' : 'secondary', text: label,
      'aria-label': label + ': ' + name });
    button.addEventListener('click', handler);
    return button;
  }
  function card(account) {
    var name = account.username;
    var base = { account_id: account.account_id, generation: account.generation };
    var item = el('li', { 'data-account': name }, [
      el('div', { 'class': 'worker-card-header' }, [
        el('h3', { text: name }),
        el('span', { 'class': 'worker-badge ' + (account.active ? 'worker-badge--ready' : 'worker-badge--not-ready'),
          text: account.active ? 'Aktywne' : 'Wyłączone' })]),
      el('p', { text: 'Rola: ' + (ROLE_NAME[account.role] || account.role) + ' · aktywne sesje: ' + account.sessions })
    ]);
    if (account.protected) {
      item.appendChild(el('p', { 'class': 'notice', text: 'Konto właściciela. Nie można go zmienić ani wyłączyć z panelu.' }));
      return item;
    }
    var ends = ' Wszystkie sesje tego konta zostaną zakończone.';
    var actions = el('div', { 'class': 'worker-card-actions' }, [
      actionButton('Zmień rolę', name, function () {
        open({ action: 'role', title: 'Zmień rolę: ' + name, submit: 'Zapisz rolę', base: base, note: ends.trim(),
          done: 'Zmieniono rolę konta ' + name + '.',
          fields: [['account-role', 'Nowa rola', roleSelect(account.role), 'role']] });
      }),
      actionButton('Nowe hasło', name, function () {
        open({ action: 'password', title: 'Nowe hasło: ' + name, submit: 'Zapisz hasło', base: base, note: ends.trim(),
          done: 'Zmieniono hasło konta ' + name + '.',
          fields: [['account-password', 'Nowe hasło (min. ' + MIN_PASSWORD + ' znaków)', newPassword(), 'password']] });
      }),
      actionButton('Zakończ sesje', name, function () {
        open({ action: 'revoke', title: 'Zakończ sesje: ' + name, submit: 'Zakończ sesje', base: base, fields: [],
          note: 'Ta osoba będzie musiała zalogować się ponownie.', done: 'Zakończono sesje konta ' + name + '.' });
      }),
      actionButton(account.active ? 'Wyłącz konto' : 'Włącz konto', name, function () {
        open({ action: 'status', title: (account.active ? 'Wyłącz konto: ' : 'Włącz konto: ') + name,
          submit: account.active ? 'Wyłącz konto' : 'Włącz konto', danger: account.active, fields: [],
          base: Object.assign({ active: !account.active }, base),
          note: account.active ? 'Ta osoba nie zaloguje się do panelu, dopóki nie włączysz konta.' + ends
            : 'Ta osoba znów będzie mogła się zalogować.',
          done: (account.active ? 'Wyłączono konto ' : 'Włączono konto ') + name + '.' });
      }, account.active)
    ]);
    item.appendChild(actions);
    return item;
  }
  function eventText(event) {
    var target = event.target || 'usunięte konto';
    var what = {
      create: 'utworzono konto ' + target + ' (' + (ROLE_NAME[event.new] || event.new) + ')',
      role: 'zmieniono rolę ' + target + ': ' + (ROLE_NAME[event.previous] || event.previous) + ' → ' + (ROLE_NAME[event.new] || event.new),
      status: (event.new === 'active' ? 'włączono konto ' : 'wyłączono konto ') + target,
      password: 'zmieniono hasło konta ' + target,
      revoke: 'zakończono sesje konta ' + target
    }[event.action] || event.action;
    return new Date(event.at * 1000).toLocaleString('pl-PL', { dateStyle: 'short', timeStyle: 'short' }) +
      ' · ' + (event.actor || '—') + ' · ' + what;
  }
  function load(message) {
    return fetch('/api/admin/users', { credentials: 'same-origin', cache: 'no-store' }).then(function (response) {
      return response.json().catch(function () { return {}; }).then(function (body) {
        if (!response.ok || !Array.isArray(body.accounts)) {
          list.replaceChildren();
          add.hidden = true;
          state.textContent = response.status === 503 ? reason(body) : 'Nie udało się odczytać kont. Zaloguj się ponownie.';
          return;
        }
        list.replaceChildren.apply(list, body.accounts.map(card));
        add.hidden = false;
        state.textContent = (message ? message + ' ' : '') + 'Liczba kont: ' + body.accounts.length + '.';
        var events = document.getElementById('account-events');
        events.replaceChildren.apply(events, (body.events || []).map(function (event) { return el('li', { text: eventText(event) }); }));
        document.getElementById('account-events-panel').hidden = !events.children.length;
      });
    }, function () { state.textContent = 'Brak połączenia z serwerem. Spróbuj ponownie.'; });
  }
  add.addEventListener('click', function () {
    open({ action: 'create', title: 'Dodaj konto', submit: 'Utwórz konto', base: {},
      note: 'Login i hasło przekaż tej osobie bezpiecznym kanałem.', done: 'Utworzono konto.',
      fields: [
        ['account-username', 'Login (małe litery, cyfry, kropka, _ i -)', el('input', { autocomplete: 'off', autocapitalize: 'none',
          spellcheck: 'false', required: 'required', maxlength: '128', pattern: '[a-z0-9._\\-]{1,128}' }), 'username'],
        ['account-role', 'Rola', roleSelect('VIEWER'), 'role'],
        ['account-password', 'Hasło (min. ' + MIN_PASSWORD + ' znaków)', newPassword(), 'password']] });
  });
  document.getElementById('accounts-refresh').addEventListener('click', function () { load(); });
  load();
})();
