// Per-Worker Admin actions, opened from the Worker's own card in one dialog, so
// nobody has to copy an identifier into a form at the top of the page.
(function () {
  'use strict';
  if (typeof window === 'undefined' || typeof document === 'undefined') return;
  // Reports a finished action (#915). Only the Worker id and a fixed text, never the token.
  window.arenaWorkerActionDone = function (key, workerId, text) {
    if (window.ArenaPanelNotify) window.ArenaPanelNotify.action(key, workerId, text);
  };
  var actions = {};
  var dialog = null;
  var current = null;
  function reset(action) {
    action.block.querySelectorAll('[role="status"], [data-result]').forEach(function (node) { node.textContent = ''; });
    action.block.querySelectorAll('input').forEach(function (input) { input.value = ''; input.removeAttribute('value'); });
    if (action.reset) action.reset();
  }
  function close() {
    if (current) reset(current);
    current = null;
    if (dialog) dialog.close();
  }
  window.ArenaWorkerActions = {
    order: ['command', 'limits', 'label', 'window', 'idle', 'release', 'rotate', 'hide'],
    register: function (key, label, block, idInputs, onReset, onOpen) {
      actions[key] = { label: label, block: block, ids: idInputs, reset: onReset, opened: onOpen };
      // Cards are drawn before the role is known: draw them again with the buttons.
      var refresh = document.getElementById('refresh-workers');
      if (refresh) window.setTimeout(function () { refresh.click(); }, 300);
    },
    list: function () {
      return this.order.filter(function (key) { return actions[key]; })
        .map(function (key) { return { key: key, label: actions[key].label }; });
    },
    close: close,
    open: function (key, workerId) {
      var action = actions[key];
      if (!action) return;
      if (!dialog) {
        dialog = document.createElement('dialog');
        dialog.className = 'worker-action-dialog';
        dialog.addEventListener('close', function () { if (current) reset(current); current = null; });
        document.body.appendChild(dialog);
      }
      if (current) reset(current);
      current = action;
      reset(action);
      var who = document.createElement('p');
      who.className = 'worker-action-target';
      who.textContent = 'Worker: ' + workerId;
      var done = document.createElement('button');
      done.type = 'button';
      done.className = 'secondary worker-action-close';
      done.textContent = '✕';
      done.setAttribute('aria-label', 'Zamknij');
      done.addEventListener('click', close);
      action.ids.forEach(function (input) {
        input.value = workerId;
        input.parentNode.hidden = true;
      });
      dialog.textContent = '';
      dialog.append(done, who, action.block);
      dialog.showModal();
      if (action.opened) action.opened(workerId);
    }
  };
})();

// Admin card: add a Worker and issue its token once (#691). Hidden unless the session role is ADMIN.
// The token is shown a single time, kept only in the DOM and never written to storage or the URL.
(function () {
  'use strict';
  var section = document.getElementById('worker-credential-admin');
  if (!section || typeof fetch !== 'function') return;
  var WORKER = /^[A-Za-z0-9_-]{8,96}$/;
  var REASONS = {
    disabled: 'Tworzenie tokenów jest wyłączone na serwerze.',
    invalid: 'Nieprawidłowe dane: identyfikator 8–96 znaków (litery, cyfry, _ i -), powtórzony identyfikator i hasło.',
    unauthorized: 'Nieprawidłowe hasło albo sesja wygasła. Zaloguj się ponownie.',
    identity_exists: 'Worker o tym identyfikatorze już istnieje. Wybierz inny identyfikator.',
    operation_conflict: 'Ta operacja została już wykonana z innymi danymi. Odśwież stronę i spróbuj ponownie.',
    unknown_worker: 'Nie ma workera o tym identyfikatorze. Sprawdź identyfikator.',
    unavailable: 'Serwer chwilowo nie może zapisać tokenu. Spróbuj za chwilę.'
  };
  var TTL = [['7 dni', 7], ['30 dni', 30], ['90 dni', 90]];

  function el(tag, props, children) {
    var node = document.createElement(tag);
    Object.keys(props || {}).forEach(function (key) {
      if (key === 'text') node.textContent = props[key];
      else node.setAttribute(key, props[key]);
    });
    (children || []).forEach(function (child) { node.appendChild(child); });
    return node;
  }
  function field(id, label, input) {
    return el('div', { 'class': 'worker-admin-field' }, [el('label', { 'for': id, text: label }), input]);
  }
  function saveLabel(workerId, label, statusNode) {
    return fetch('/api/admin/worker-labels/set', {
      method: 'POST', credentials: 'same-origin', cache: 'no-store',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ worker_id: workerId, label: label })
    }).then(function (response) {
      return response.json().catch(function () { return {}; }).then(function (body) { return response.ok && body.ok; });
    }, function () { return false; }).then(function (ok) {
      statusNode.textContent = ok ? (label ? 'Zapisano nazwę: ' + label + '.' : 'Usunięto nazwę.') : 'Nie udało się zapisać nazwy.';
      var refresh = document.getElementById('refresh-workers');
      if (ok && refresh) refresh.click();
      return ok;
    });
  }
  function buildRename() {
    var block = el('div');
    var heading = el('h3', { text: 'Zmień nazwę wyświetlaną workera' });
    var idInput = el('input', { id: 'worker-label-id', autocomplete: 'off', spellcheck: 'false', maxlength: '96', required: 'required', list: 'worker-label-ids' });
    var ids = el('datalist', { id: 'worker-label-ids' });
    var nameInput = el('input', { id: 'worker-label-name', autocomplete: 'off', maxlength: '40', spellcheck: 'false' });
    var save = el('button', { type: 'submit', 'class': 'secondary', text: 'Zapisz nazwę' });
    var note = el('p', { id: 'worker-label-status', role: 'status', 'aria-live': 'polite' });
    var rename = el('form', { id: 'worker-label-form', 'class': 'worker-admin-form' }, [
      field('worker-label-id', 'Identyfikator workera', idInput), ids,
      field('worker-label-name', 'Nowa nazwa (puste usuwa nazwę)', nameInput), save]);
    block.appendChild(heading); block.appendChild(rename); block.appendChild(note);
    fetch('/api/remote-workers/registry', { credentials: 'same-origin', cache: 'no-store' })
      .then(function (response) { return response.ok ? response.json() : { workers: [] }; })
      .then(function (data) {
        (data.workers || []).forEach(function (worker) { ids.appendChild(el('option', { value: worker.worker_id })); });
      }, function () { /* the id can still be typed */ });
    rename.addEventListener('submit', function (event) {
      event.preventDefault();
      var id = idInput.value.trim();
      if (!WORKER.test(id)) { note.textContent = REASONS.invalid; return; }
      save.disabled = true;
      var name = nameInput.value.trim();
      saveLabel(id, name, note).then(function (ok) {
        save.disabled = false;
        if (ok) window.arenaWorkerActionDone('label', id, name ? 'Zmieniono nazwę Workera' : 'Usunięto nazwę Workera');
      });
    });
    window.ArenaWorkerActions.register('label', 'Zmień nazwę', block, [idInput]);
  }
  function operationId() {
    var bytes = new Uint8Array(16);
    crypto.getRandomValues(bytes);
    return Array.prototype.map.call(bytes, function (b) { return ('0' + b.toString(16)).slice(-2); }).join('');
  }

  function build() {
    var heading = el('h2', { id: 'worker-admin-heading', text: 'Dodaj workera i wygeneruj token' });
    var hint = el('p', { text: 'Aplikacja Worker sama generuje identyfikator (możesz go tam zmienić). Skopiuj go tutaj, wygeneruj token i wklej token w tej samej aplikacji. Token zobaczysz tylko raz.' });
    var workerId = el('input', { id: 'worker-admin-id', name: 'worker_id', autocomplete: 'off', maxlength: '96', minlength: '8', required: 'required', pattern: '[A-Za-z0-9_\\-]{8,96}', spellcheck: 'false' });
    var confirmId = el('input', { id: 'worker-admin-confirm', name: 'confirm_worker_id', autocomplete: 'off', maxlength: '96', required: 'required', spellcheck: 'false' });
    var labelInput = el('input', { id: 'worker-admin-label', name: 'label', autocomplete: 'off', maxlength: '40', spellcheck: 'false' });
    var ttl = el('select', { id: 'worker-admin-ttl', name: 'ttl' }, TTL.map(function (item, index) {
      var option = el('option', { value: String(item[1]), text: item[0] });
      if (index === 1) option.setAttribute('selected', 'selected');
      return option;
    }));
    var password = el('input', { id: 'worker-admin-password', name: 'step_up_password', type: 'password', autocomplete: 'current-password', required: 'required', maxlength: '1024' });
    var submit = el('button', { type: 'submit', text: 'Wygeneruj token' });
    var status = el('p', { id: 'worker-admin-status', role: 'status', 'aria-live': 'polite' });
    var result = el('div', { id: 'worker-admin-result' });
    var form = el('form', { id: 'worker-admin-form', 'class': 'worker-admin-form' }, [
      field('worker-admin-id', 'Identyfikator workera (skopiuj z aplikacji Worker, pole „Identyfikator komputera”)', workerId),
      field('worker-admin-confirm', 'Wklej ponownie ten sam identyfikator', confirmId),
      field('worker-admin-label', 'Nazwa wyświetlana (opcjonalnie, np. Telefon Marcina)', labelInput),
      field('worker-admin-ttl', 'Ważność tokenu', ttl),
      field('worker-admin-password', 'Twoje hasło (potwierdzenie)', password),
      submit
    ]);
    section.setAttribute('aria-labelledby', 'worker-admin-heading');
    section.appendChild(heading); section.appendChild(hint); section.appendChild(form);
    section.appendChild(status); section.appendChild(result);

    var pending = null; // keeps one operation id per identical submission so a retry is a replay, not a duplicate
    function showToken(token, body) {
      result.textContent = '';
      var output = el('input', { id: 'worker-admin-token', readonly: 'readonly', 'aria-label': 'Token workera', spellcheck: 'false' });
      output.value = token;
      var copy = el('button', { type: 'button', 'class': 'secondary', text: 'Kopiuj token' });
      copy.addEventListener('click', function () {
        output.select();
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(token).then(function () { status.textContent = 'Token skopiowany.'; },
            function () { status.textContent = 'Nie udało się skopiować. Zaznacz token i skopiuj ręcznie.'; });
        } else { status.textContent = 'Zaznacz token i skopiuj ręcznie.'; }
      });
      var close = el('button', { type: 'button', 'class': 'secondary', text: 'Gotowe, usuń token z ekranu' });
      close.addEventListener('click', function () { output.value = ''; result.textContent = ''; status.textContent = 'Token usunięty z ekranu.'; });
      result.appendChild(el('p', { 'class': 'notice', text: 'Token dla ' + body.worker_id + ' (ważny do ' + new Date(body.expires_at * 1000).toLocaleString('pl-PL') + '). Nie zobaczysz go ponownie.' }));
      result.appendChild(output); result.appendChild(copy); result.appendChild(close);
    }
    form.addEventListener('submit', function (event) {
      event.preventDefault();
      result.textContent = '';
      var id = workerId.value.trim();
      if (!WORKER.test(id) || confirmId.value.trim() !== id) { status.textContent = REASONS.invalid; return; }
      var days = parseInt(ttl.value, 10);
      var signature = id + '|' + days;
      if (!pending || pending.signature !== signature) pending = { signature: signature, operation: operationId() };
      submit.disabled = true; status.textContent = 'Wysyłam…';
      fetch('/api/admin/worker-credentials/create', {
        method: 'POST', credentials: 'same-origin', cache: 'no-store',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ operation_id: pending.operation, worker_id: id, ttl_seconds: days * 86400, confirm_worker_id: id, step_up_password: password.value })
      }).then(function (response) {
        return response.json().catch(function () { return {}; }).then(function (body) { return { status: response.status, body: body }; });
      }).then(function (reply) {
        password.value = '';
        if (reply.status === 201 && reply.body && typeof reply.body.token === 'string') {
          status.textContent = 'Utworzono workera ' + reply.body.worker_id + '.';
          showToken(reply.body.token, reply.body); pending = null;
          window.arenaWorkerActionDone('create', reply.body.worker_id, 'Dodano Workera');
          if (labelInput.value.trim()) saveLabel(reply.body.worker_id, labelInput.value.trim(), status);
          form.reset();
        } else if (reply.status === 200 && reply.body && reply.body.committed) {
          status.textContent = 'Ta operacja została już wykonana, a token był pokazany wcześniej. Wybierz nowy identyfikator.';
          pending = null;
        } else if (reply.status === 401 && reply.body && reply.body.reason_code !== 'unauthorized') {
          status.textContent = REASONS.unauthorized;
        } else {
          status.textContent = REASONS[reply.body && reply.body.reason_code] || 'Nie udało się utworzyć tokenu.';
        }
      }, function () { password.value = ''; status.textContent = 'Brak połączenia z serwerem.'; })
        .then(function () { submit.disabled = false; });
    });
  }

  function setHidden(id, hidden, note, done) {
    fetch('/api/admin/worker-labels/hide', {
      method: 'POST', credentials: 'same-origin', cache: 'no-store',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ worker_id: id, hidden: hidden })
    }).then(function (response) {
      return response.json().catch(function () { return {}; }).then(function (body) { return response.ok && body.ok; });
    }, function () { return false; }).then(function (ok) {
      note.textContent = ok ? (hidden ? 'Ukryto ' + id + '.' : 'Pokazano ' + id + ' ponownie.') : 'Nie udało się zmienić widoczności workera.';
      if (ok) {
        var refresh = document.getElementById('refresh-workers'); if (refresh) refresh.click();
        window.arenaWorkerActionDone('hide', id, hidden ? 'Ukryto Workera' : 'Pokazano Workera ponownie');
      }
      done(ok);
    });
  }
  function buildHide() {
    var heading = el('h3', { text: 'Ukryte workery' });
    var list = el('ul', { id: 'worker-hidden-list' });
    var listNote = el('p', { id: 'worker-hidden-status', role: 'status', 'aria-live': 'polite' });
    var wrapper = el('div', { id: 'worker-hidden' }, [heading, list, listNote]);
    wrapper.hidden = true;
    section.appendChild(wrapper);
    function load() {
      fetch('/api/remote-workers/registry', { credentials: 'same-origin', cache: 'no-store' })
        .then(function (response) { return response.ok ? response.json() : {}; })
        .then(function (data) {
          var hidden = data.hidden_workers || [];
          list.textContent = '';
          hidden.forEach(function (id) {
            var show = el('button', { type: 'button', 'class': 'secondary', text: 'Pokaż ponownie' });
            show.addEventListener('click', function () {
              show.disabled = true;
              setHidden(id, false, listNote, function (ok) { show.disabled = false; if (ok) load(); });
            });
            list.appendChild(el('li', {}, [el('span', { text: id + ' ' }), show]));
          });
          wrapper.hidden = !hidden.length;
        }, function () { /* the list stays as it was */ });
    }
    var block = el('div');
    var idInput = el('input', { id: 'worker-hide-id', autocomplete: 'off', spellcheck: 'false', maxlength: '96', required: 'required' });
    var hideButton = el('button', { type: 'submit', 'class': 'secondary', text: 'Ukryj' });
    var note = el('p', { id: 'worker-hide-status', role: 'status', 'aria-live': 'polite' });
    var form = el('form', { id: 'worker-hide-form', 'class': 'worker-admin-form' }, [
      field('worker-hide-id', 'Identyfikator workera', idInput), hideButton]);
    block.appendChild(el('h3', { text: 'Ukryj workera na liście' }));
    block.appendChild(el('p', { text: 'Ukrycie tylko usuwa workera z listy (nic nie kasuje, token i działanie zostają). Możesz go w każdej chwili pokazać ponownie.' }));
    block.appendChild(form); block.appendChild(note);
    form.addEventListener('submit', function (event) {
      event.preventDefault();
      var id = idInput.value.trim();
      if (!WORKER.test(id)) { note.textContent = REASONS.invalid; return; }
      hideButton.disabled = true;
      setHidden(id, true, note, function (ok) {
        hideButton.disabled = false;
        if (ok) { load(); window.ArenaWorkerActions.close(); }
      });
    });
    window.ArenaWorkerActions.register('hide', 'Ukryj', block, [idInput]);
    load();
  }

  function buildPreparationRelease() {
    var block = el('div');
    var heading = el('h3', { text: 'Zwolnij rezerwację pobierania modelu' });
    var hint = el('p', { text: 'Tylko gdy telefon zaczął pobierać model GGUF i nie zgłosił końca (np. stracił sieć), a rezerwacja już wygasła. Telefon musi potem ponownie zgłosić gotowość.' });
    var idInput = el('input', { id: 'worker-prep-release-id', autocomplete: 'off', spellcheck: 'false', maxlength: '96', required: 'required' });
    var confirmId = el('input', { id: 'worker-prep-release-confirm', autocomplete: 'off', spellcheck: 'false', maxlength: '96', required: 'required' });
    var submit = el('button', { type: 'submit', 'class': 'secondary', text: 'Zwolnij rezerwację' });
    var note = el('p', { id: 'worker-prep-release-status', role: 'status', 'aria-live': 'polite' });
    var form = el('form', { id: 'worker-prep-release-form', 'class': 'worker-admin-form' }, [
      field('worker-prep-release-id', 'Identyfikator workera', idInput),
      field('worker-prep-release-confirm', 'Powtórz identyfikator', confirmId), submit]);
    var MESSAGES = {
      not_expired: 'Rezerwacja jeszcze trwa (do 15 minut). Poczekaj albo dokończ pobieranie na telefonie.',
      no_reservation: 'Ten worker nie ma rezerwacji pobierania.',
      conflict: 'Worker ma inny otwarty stan (zadanie, aktualizację). Nic nie zmieniono.',
      invalid: REASONS.invalid
    };
    block.appendChild(heading); block.appendChild(hint); block.appendChild(form); block.appendChild(note);
    form.addEventListener('submit', function (event) {
      event.preventDefault();
      var id = idInput.value.trim();
      if (!WORKER.test(id) || confirmId.value.trim() !== id) { note.textContent = REASONS.invalid; return; }
      submit.disabled = true; note.textContent = 'Wysyłam…';
      fetch('/api/admin/worker-preparation/release', {
        method: 'POST', credentials: 'same-origin', cache: 'no-store',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ worker_id: id, confirm_worker_id: id })
      }).then(function (response) {
        return response.json().catch(function () { return {}; }).then(function (body) { return { ok: response.ok && body.ok, body: body }; });
      }, function () { return { ok: false, body: {} }; }).then(function (reply) {
        note.textContent = reply.ok ? 'Zwolniono rezerwację workera ' + id + '.'
          : (MESSAGES[reply.body && reply.body.reason_code] || 'Nie udało się zwolnić rezerwacji.');
        if (reply.ok) {
          form.reset(); var refresh = document.getElementById('refresh-workers'); if (refresh) refresh.click();
          window.arenaWorkerActionDone('release', id, 'Zwolniono rezerwację');
        }
        submit.disabled = false;
      });
    });
    window.ArenaWorkerActions.register('release', 'Zwolnij rezerwację', block, [idInput, confirmId]);
  }

  function buildConfirmIdle() {
    var block = el('div');
    var heading = el('h3', { text: 'Potwierdź bezczynność workera po restarcie' });
    var hint = el('p', { text: 'Awaryjna akcja Admina, gdy worker utknął w stanie unknown po awarii lub nieplanowanym restarcie (czyste restarty odzyskują stan automatycznie). Potwierdź tylko, gdy telefon nie liczy starego zadania.' });
    var idInput = el('input', { id: 'worker-confirm-idle-id', autocomplete: 'off', spellcheck: 'false', maxlength: '96', required: 'required' });
    var confirmId = el('input', { id: 'worker-confirm-idle-confirm', autocomplete: 'off', spellcheck: 'false', maxlength: '96', required: 'required' });
    var submit = el('button', { type: 'submit', 'class': 'secondary', text: 'Potwierdź bezczynność' });
    var note = el('p', { id: 'worker-confirm-idle-status', role: 'status', 'aria-live': 'polite' });
    var form = el('form', { id: 'worker-confirm-idle-form', 'class': 'worker-admin-form' }, [
      field('worker-confirm-idle-id', 'Identyfikator workera', idInput),
      field('worker-confirm-idle-confirm', 'Powtórz identyfikator', confirmId), submit]);
    var MESSAGES = {
      not_eligible: 'Ten worker nie jest w stanie unknown bez aktywnego zadania.',
      conflict: 'Worker ma aktywną rezerwację, blokadę lub niezastosowany wynik. Nic nie zmieniono.',
      invalid: REASONS.invalid
    };
    block.appendChild(heading); block.appendChild(hint); block.appendChild(form); block.appendChild(note);
    form.addEventListener('submit', function (event) {
      event.preventDefault();
      var id = idInput.value.trim();
      if (!WORKER.test(id) || confirmId.value.trim() !== id) { note.textContent = REASONS.invalid; return; }
      submit.disabled = true; note.textContent = 'Wysyłam…';
      fetch('/api/admin/worker-recovery/confirm-idle', {
        method: 'POST', credentials: 'same-origin', cache: 'no-store',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ worker_id: id, confirm_worker_id: id })
      }).then(function (response) {
        return response.json().catch(function () { return {}; }).then(function (body) { return { ok: response.ok && body.ok, body: body }; });
      }, function () { return { ok: false, body: {} }; }).then(function (reply) {
        note.textContent = reply.ok ? 'Potwierdzono bezczynność workera ' + id + ' (idle_confirmed).'
          : (MESSAGES[reply.body && reply.body.reason_code] || 'Nie udało się potwierdzić bezczynności.');
        if (reply.ok) {
          form.reset(); var refresh = document.getElementById('refresh-workers'); if (refresh) refresh.click();
          window.arenaWorkerActionDone('idle', id, 'Potwierdzono bezczynność');
        }
        submit.disabled = false;
      });
    });
    window.ArenaWorkerActions.register('idle', 'Potwierdź bezczynność', block, [idInput, confirmId]);
  }

  function buildRotate() {
    var block = el('div');
    var heading = el('h3', { text: 'Wygeneruj nowy token dla istniejącego workera' });
    var hint = el('p', { text: 'Identyfikator zostaje ten sam. Poprzedni token przestaje działać od razu, a nowy wklejasz w aplikacji Worker. Token zobaczysz tylko raz.' });
    var idInput = el('input', { id: 'worker-rotate-id', autocomplete: 'off', spellcheck: 'false', maxlength: '96', required: 'required', list: 'worker-rotate-ids' });
    var ids = el('datalist', { id: 'worker-rotate-ids' });
    var confirmId = el('input', { id: 'worker-rotate-confirm', autocomplete: 'off', spellcheck: 'false', maxlength: '96', required: 'required' });
    var ttl = el('select', { id: 'worker-rotate-ttl' }, TTL.map(function (item, index) {
      var option = el('option', { value: String(item[1]), text: item[0] });
      if (index === 1) option.setAttribute('selected', 'selected');
      return option;
    }));
    var password = el('input', { id: 'worker-rotate-password', type: 'password', autocomplete: 'current-password', required: 'required', maxlength: '1024' });
    var submit = el('button', { type: 'submit', text: 'Wygeneruj nowy token' });
    var status = el('p', { id: 'worker-rotate-status', role: 'status', 'aria-live': 'polite' });
    var result = el('div', { id: 'worker-rotate-result', 'data-result': '' });
    var form = el('form', { id: 'worker-rotate-form', 'class': 'worker-admin-form' }, [
      field('worker-rotate-id', 'Identyfikator workera', idInput), ids,
      field('worker-rotate-confirm', 'Powtórz identyfikator', confirmId),
      field('worker-rotate-ttl', 'Ważność nowego tokenu', ttl),
      field('worker-rotate-password', 'Twoje hasło (potwierdzenie)', password), submit]);
    block.appendChild(heading); block.appendChild(hint); block.appendChild(form);
    block.appendChild(status); block.appendChild(result);
    fetch('/api/remote-workers/registry', { credentials: 'same-origin', cache: 'no-store' })
      .then(function (response) { return response.ok ? response.json() : { workers: [] }; })
      .then(function (data) {
        (data.workers || []).forEach(function (worker) { ids.appendChild(el('option', { value: worker.worker_id })); });
      }, function () { /* the id can still be typed */ });
    var pending = null;
    form.addEventListener('submit', function (event) {
      event.preventDefault();
      result.textContent = '';
      var id = idInput.value.trim();
      if (!WORKER.test(id) || confirmId.value.trim() !== id) { status.textContent = REASONS.invalid; return; }
      var days = parseInt(ttl.value, 10);
      var signature = id + '|' + days;
      if (!pending || pending.signature !== signature) pending = { signature: signature, operation: operationId() };
      submit.disabled = true; status.textContent = 'Wysyłam…';
      fetch('/api/admin/worker-credentials/rotate', {
        method: 'POST', credentials: 'same-origin', cache: 'no-store',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ operation_id: pending.operation, worker_id: id, ttl_seconds: days * 86400, confirm_worker_id: id, step_up_password: password.value })
      }).then(function (response) {
        return response.json().catch(function () { return {}; }).then(function (body) { return { status: response.status, body: body }; });
      }).then(function (reply) {
        password.value = '';
        if (reply.status === 201 && reply.body && typeof reply.body.token === 'string') {
          status.textContent = 'Nowy token dla ' + reply.body.worker_id + ' jest gotowy. Poprzedni token już nie działa.';
          var output = el('input', { id: 'worker-rotate-token', readonly: 'readonly', 'aria-label': 'Nowy token workera', spellcheck: 'false' });
          output.value = reply.body.token;
          var copy = el('button', { type: 'button', 'class': 'secondary', text: 'Kopiuj token' });
          copy.addEventListener('click', function () {
            output.select();
            if (navigator.clipboard && navigator.clipboard.writeText) {
              navigator.clipboard.writeText(reply.body.token).then(function () { status.textContent = 'Token skopiowany.'; },
                function () { status.textContent = 'Nie udało się skopiować. Zaznacz token i skopiuj ręcznie.'; });
            } else { status.textContent = 'Zaznacz token i skopiuj ręcznie.'; }
          });
          var close = el('button', { type: 'button', 'class': 'secondary', text: 'Gotowe, usuń token z ekranu' });
          close.addEventListener('click', function () { output.value = ''; result.textContent = ''; status.textContent = 'Token usunięty z ekranu.'; });
          result.appendChild(el('p', { 'class': 'notice', text: 'Ważny do ' + new Date(reply.body.expires_at * 1000).toLocaleString('pl-PL') + '. Nie zobaczysz go ponownie.' }));
          result.appendChild(output); result.appendChild(copy); result.appendChild(close);
          window.arenaWorkerActionDone('rotate', reply.body.worker_id, 'Wygenerowano nowy token');
          pending = null; form.reset();
        } else if (reply.status === 200 && reply.body && reply.body.committed) {
          status.textContent = 'Ta operacja została już wykonana, a token był pokazany wcześniej. Wygeneruj nowy.';
          pending = null;
        } else if (reply.status === 401 && reply.body && reply.body.reason_code !== 'unauthorized') {
          status.textContent = REASONS.unauthorized;
        } else {
          status.textContent = REASONS[reply.body && reply.body.reason_code] || 'Nie udało się wygenerować tokenu.';
        }
      }, function () { password.value = ''; status.textContent = 'Brak połączenia z serwerem.'; })
        .then(function () { submit.disabled = false; });
    });
    window.ArenaWorkerActions.register('rotate', 'Nowy token', block, [idInput, confirmId]);
  }

  fetch('/api/auth/status', { credentials: 'same-origin', cache: 'no-store' })
    .then(function (response) { return response.ok ? response.json() : {}; })
    .then(function (data) {
      if (data && data.authenticated && data.role === 'ADMIN') { section.hidden = false; build(); buildRename(); buildHide(); buildRotate(); buildPreparationRelease(); buildConfirmIdle(); }
    }, function () { /* card stays hidden */ });
})();

// Admin card: "allow update now" for one idle phone (#473 physical test). Hidden unless ADMIN.
// It only gives Arena's 30-second fresh-idle evidence; the phone still verifies the APK,
// reserves the update atomically and Android asks for its own consent.
(function () {
  'use strict';
  var section = document.getElementById('worker-update-window-admin');
  if (!section || typeof fetch !== 'function') return;
  var WORKER = /^[A-Za-z0-9_-]{8,96}$/;
  var REASONS = {
    disabled: 'Ta funkcja jest wyłączona na serwerze (ARENA_WORKER_UPDATE_WINDOW_ADMIN).',
    invalid: 'Nieprawidłowe dane: identyfikator 8–96 znaków, powtórzony identyfikator i hasło.',
    unauthorized: 'Nieprawidłowe hasło albo sesja wygasła. Zaloguj się ponownie.',
    not_idle: 'Arena nie może potwierdzić bezczynności: Worker ma zadanie, rezerwację lub inny nierozliczony stan albo nieaktywny token.',
    unavailable: 'Serwer chwilowo nie może zapisać potwierdzenia. Spróbuj za chwilę.'
  };
  function el(tag, props, children) {
    var node = document.createElement(tag);
    Object.keys(props || {}).forEach(function (key) {
      if (key === 'text') node.textContent = props[key];
      else node.setAttribute(key, props[key]);
    });
    (children || []).forEach(function (child) { node.appendChild(child); });
    return node;
  }
  function field(id, label, input) {
    return el('div', { 'class': 'worker-admin-field' }, [el('label', { 'for': id, text: label }), input]);
  }
  function build() {
    var block = el('div');
    var heading = el('h3', { id: 'worker-window-heading', text: 'Zezwól na aktualizację teraz' });
    var hint = el('p', { text: 'Arena potwierdzi przez 30 sekund, że telefon jest bezczynny. W tym czasie w aplikacji Worker dotknij „Zainstaluj aktualizację”. Telefon nadal sprawdza podpis APK, a Android poprosi o zgodę.' });
    var workerId = el('input', { id: 'worker-window-id', name: 'worker_id', autocomplete: 'off', maxlength: '96', minlength: '8', required: 'required', pattern: '[A-Za-z0-9_\\-]{8,96}', spellcheck: 'false' });
    var confirmId = el('input', { id: 'worker-window-confirm', name: 'confirm_worker_id', autocomplete: 'off', maxlength: '96', required: 'required', spellcheck: 'false' });
    var password = el('input', { id: 'worker-window-password', name: 'step_up_password', type: 'password', autocomplete: 'current-password', required: 'required', maxlength: '1024' });
    var submit = el('button', { type: 'submit', text: 'Zezwól na 30 sekund' });
    var status = el('p', { id: 'worker-window-status', role: 'status', 'aria-live': 'polite' });
    var form = el('form', { id: 'worker-window-form', 'class': 'worker-admin-form' }, [
      field('worker-window-id', 'Identyfikator workera', workerId),
      field('worker-window-confirm', 'Powtórz identyfikator', confirmId),
      field('worker-window-password', 'Twoje hasło (potwierdzenie)', password),
      submit
    ]);
    block.appendChild(heading); block.appendChild(hint); block.appendChild(form); block.appendChild(status);
    var timer = null;
    function countdown(expiresAt) {
      if (timer) clearInterval(timer);
      function tick() {
        var left = Math.round(expiresAt - Date.now() / 1000);
        if (left <= 0) { clearInterval(timer); timer = null; status.textContent = 'Okno wygasło. W razie potrzeby zezwól ponownie.'; return; }
        status.textContent = 'Zezwolono. Masz ' + left + ' s, żeby dotknąć „Zainstaluj aktualizację” w aplikacji Worker.';
      }
      tick(); timer = setInterval(tick, 1000);
    }
    form.addEventListener('submit', function (event) {
      event.preventDefault();
      var id = workerId.value.trim();
      if (!WORKER.test(id) || confirmId.value.trim() !== id) { status.textContent = REASONS.invalid; return; }
      submit.disabled = true; status.textContent = 'Wysyłam…';
      fetch('/api/admin/worker-update-window/open', {
        method: 'POST', credentials: 'same-origin', cache: 'no-store',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ worker_id: id, confirm_worker_id: id, step_up_password: password.value })
      }).then(function (response) {
        return response.json().catch(function () { return {}; }).then(function (body) { return { status: response.status, body: body }; });
      }).then(function (reply) {
        password.value = '';
        if (reply.status === 200 && reply.body && reply.body.opened === true && typeof reply.body.window_seconds === 'number') {
          var expiresAt = Date.now() / 1000 + reply.body.window_seconds;
          countdown(expiresAt);
          if (window.ArenaPanelNotify) window.ArenaPanelNotify.countdown(id, expiresAt);
        } else {
          status.textContent = REASONS[reply.body && reply.body.reason_code] || 'Nie udało się zezwolić na aktualizację.';
        }
      }, function () { password.value = ''; status.textContent = 'Brak połączenia z serwerem.'; })
        .then(function () { submit.disabled = false; });
    });
    window.ArenaWorkerActions.register('window', 'Zezwól na aktualizację', block, [workerId, confirmId],
      function () { if (timer) { clearInterval(timer); timer = null; } });
  }
  fetch('/api/auth/status', { credentials: 'same-origin', cache: 'no-store' })
    .then(function (response) { return response.ok ? response.json() : {}; })
    .then(function (data) {
      if (data && data.authenticated && data.role === 'ADMIN') { build(); }
    }, function () { /* card stays hidden */ });
})();
