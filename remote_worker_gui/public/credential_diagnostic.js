// #465: passive observation only. Never invoke the operational token-status
// command, even when there is no observation or this command is unsupported.
// Optional presentation hook; a no-op on non-Android platforms.
let invalidateCredentialDiagnosticView = () => {};
(() => {
  // Presentation only; the Rust command is independently Android-gated.
  // Do not probe a native command or alter existing desktop controls.
  if (!/Android/i.test(navigator.userAgent)) return;
  document.getElementById('credentialDiagnosticPanel').hidden = false;
  const button = document.getElementById('inspectCredentialDiagnostic');
  const clear = document.getElementById('clearCredentialDiagnostic');
  const output = document.getElementById('credentialDiagnosticResult');
  const unavailable = 'Brak obserwacji — przyczyna nieustalona.';
  const messages = Object.freeze({
    SAVED: 'Poprawny lokalny rekord.',
    LEGACY_UNBOUND: 'Odczyt zgodny ze starszym formatem bez powiązania (pochodzenie niepotwierdzone). Nie resetuj danych aplikacji.',
    RECORD_INVALID: 'Nieprawidłowy rekord. Nie resetuj danych aplikacji.',
    RECORD_VERSION_UNSUPPORTED: 'Nieobsługiwana wersja rekordu.',
    ENVELOPE_INVALID: 'Nieprawidłowa koperta szyfrowania.',
    KEY_UNAVAILABLE: 'Nie można uzyskać dostępu do klucza.',
    DECRYPT_FAILED: 'Nie udało się potwierdzić odszyfrowania.',
    STORAGE_UNAVAILABLE: 'Magazyn niedostępny.',
    JNI_ERROR: 'Błąd natywnego interfejsu.',
    COMMIT_UNCERTAIN: 'Niepewny wynik wcześniejszego zapisu poświadczeń lub dziennika.',
    UNKNOWN: 'Przyczyna nieustalona.'
  });
  const historical = 'Ostatni wynik odczytu w tej sesji (nie jest bieżącym stanem): ';
  function display(text) {
    if (typeof text !== 'string' || text.length > 512 || !/^[\x20-\x7e]*$/.test(text)) return unavailable;
    let value;
    try { value = JSON.parse(text); } catch (_) { return unavailable; }
    if (!value || Array.isArray(value) || typeof value !== 'object'
      || value.schema_version !== 1 || value.target_match !== 'not_applicable'
      || typeof value.reason_code !== 'string' || !Object.hasOwn(messages, value.reason_code)) return unavailable;
    const state = value.reason_code === 'SAVED' ? 'saved' : 'unavailable';
    if (value.state !== state || !['none', 'last_native_read'].includes(value.observation)
      || (value.observation === 'none' && value.reason_code !== 'UNKNOWN')) return unavailable;
    const canonical = JSON.stringify({
      schema_version: 1, state, reason_code: value.reason_code,
      target_match: 'not_applicable', observation: value.observation
    });
    // Exact canonical text rejects duplicates, extra keys, reordered fields,
    // escapes, non-integer versions and noncanonical whitespace.
    if (canonical !== text) return unavailable;
    return value.observation === 'none' ? unavailable : historical + messages[value.reason_code];
  }

  let revision = 0, inFlight = false;
  function invalidate() {
    ++revision;
    output.textContent = '';
  }
  invalidateCredentialDiagnosticView = invalidate;
  clear.addEventListener('click', invalidate);
  for (const id of ['server', 'workerId', 'code']) {
    document.getElementById(id).addEventListener('input', invalidate, true);
    document.getElementById(id).addEventListener('change', invalidate, true);
  }
  for (const id of ['saveToken', 'forgetToken', 'disconnect', 'pair']) {
    document.getElementById(id).addEventListener('click', invalidate, true);
  }
  document.addEventListener('visibilitychange', () => { if (document.hidden) invalidate(); });
  window.addEventListener('pagehide', invalidate);
  button.addEventListener('click', async () => {
    if (inFlight || document.hidden) return;
    const request = ++revision;
    const credentialRevision = tokenStateRevision;
    const target = connectionSnapshot();
    const current = () => request === revision && !document.hidden
      && credentialRevision === tokenStateRevision && connectionIsCurrent(target);
    inFlight = true;
    button.disabled = true;
    output.textContent = 'Odczyt ostatniej obserwacji…';
    try {
      const invoke = window.__TAURI__?.core?.invoke;
      const result = typeof invoke === 'function' ? await invoke('inspect_worker_credential_diagnostic') : null;
      if (current()) output.textContent = display(result);
    } catch (_) {
      if (current()) output.textContent = unavailable;
    } finally {
      // If an existing operational revision changed programmatically, remove
      // the pending label; do not overwrite a newer invalidation.
      if (request === revision && !current()) output.textContent = '';
      inFlight = false;
      button.disabled = false;
    }
  });
})();
