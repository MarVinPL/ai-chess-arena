(() => {
  'use strict';

  const hasDom = typeof document !== 'undefined';
  const registry = hasDom ? document.getElementById('worker-registry') : null;
  const status = hasDom ? document.getElementById('registry-state') : null;
  const summary = hasDom ? document.getElementById('worker-summary') : null;
  const refresh = hasDom ? document.getElementById('refresh-workers') : null;
  const presence = {online: 'Online', stale: 'Sygnał nieświeży', offline: 'Offline', unknown: 'Brak sygnału'};
  const credentials = {active: 'Aktywne', expired: 'Wygasłe', revoked: 'Cofnięte'};
  const safety = {running: 'Zadanie w toku', idle_confirmed: 'Potwierdzona bezczynność'};
  const channels = {latest: 'Latest', 'pre-release': 'Pre-release'};
  const evidence = {declared: 'Deklaracja aplikacji', package_manager: 'Odczyt Package Managera'};
  const readinessLabels = {ready: 'Gotowy', busy: 'Zajęty', not_ready: 'Niegotowy'};
  const readinessReasons = {
    active_job: 'Zadanie w toku',
    credential_revoked: 'Poświadczenia cofnięte',
    credential_expired: 'Poświadczenia wygasłe',
    heartbeat_stale: 'Sygnał Workera nieświeży',
    heartbeat_offline: 'Worker offline',
    heartbeat_missing: 'Brak sygnału Workera',
    not_idle: 'Brak potwierdzonej bezczynności',
    journal_init_fenced: 'Blokada inicjalizacji dziennika',
    unapplied_result: 'Niezastosowany wynik zadania',
    update_hold: 'Wstrzymanie aktualizacji',
    model_maintenance_hold: 'Konserwacja cache modelu',
    resource_reserved: 'Aktywna rezerwacja zasobów',
  };
  const thermalLabels = {
    0: 'Norma (0)',
    1: 'Lekkie (1)',
    2: 'Umiarkowane (2)',
    3: 'Wysokie (3)',
    4: 'Krytyczne (4)',
    5: 'Awaryjne (5)',
    6: 'Wyłączenie (6)',
  };
  const jobStatuses = {success: 'Sukces', error: 'Błąd', cancelled: 'Przerwane'};
  const SMOKE_TEST_PRESETS = Object.freeze([
    Object.freeze({
      id: 'start',
      label: 'Pozycja startowa',
      fen: 'rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1',
    }),
    Object.freeze({
      id: 'mate_in_1',
      label: 'Mat w 1 (Re8#)',
      fen: '6k1/5ppp/8/8/8/8/5PPP/4R1K1 w - - 0 1',
    }),
    Object.freeze({
      id: 'scholars_mate',
      label: 'Mat szewski (Qxf7#)',
      fen: 'r1bqkb1r/pppp1ppp/2n2n2/4p2Q/2B1P3/8/PPPP1PPP/RNB1K1NR w KQkq - 4 4',
    }),
    Object.freeze({
      id: 'custom',
      label: 'Własny FEN',
      fen: '',
    }),
  ]);
  const SMOKE_TEST_ENDPOINT = '/api/remote-workers/smoke-test';
  const SMOKE_TEST_DEFAULT_TIMEOUT_S = 8;
  const smokeResults = new Map();
  const smokeDrafts = new Map();
  const readOptions = {credentials: 'same-origin', cache: 'no-store'};
  const dateFormat = new Intl.DateTimeFormat('pl-PL', {dateStyle: 'short', timeStyle: 'medium'});
  const formatTime = value => Number.isFinite(value) ? dateFormat.format(value * 1000) : 'Brak danych';
  const formatNumber = (value, suffix = '') => Number.isFinite(value)
    ? value.toLocaleString('pl-PL', {maximumFractionDigits: 1}) + suffix : null;
  const formatMiB = value => Number.isFinite(value) ? formatNumber(value / 1048576, ' MiB') : null;
  const formatDuration = ms => {
    if (!Number.isFinite(ms) || ms < 0) return '—';
    if (ms < 1000) return `${Math.round(ms)} ms`;
    if (ms < 60_000) return `${(ms / 1000).toLocaleString('pl-PL', {maximumFractionDigits: 1})} s`;
    return `${(ms / 60_000).toLocaleString('pl-PL', {maximumFractionDigits: 1})} min`;
  };

  function resolveSmokeTestFen(presetId, customFen = '') {
    if (presetId === 'custom') {
      return typeof customFen === 'string' ? customFen.trim() : '';
    }
    const found = SMOKE_TEST_PRESETS.find(item => item.id === presetId);
    return found ? found.fen : SMOKE_TEST_PRESETS[0].fen;
  }

  function normalizeSmokeTestResult(payload, httpStatus) {
    const data = payload && typeof payload === 'object' ? payload : {};
    const uci = typeof data.uci === 'string' && data.uci.trim() ? data.uci.trim() : null;
    const latencyMs = Number.isFinite(data.latency_ms) && data.latency_ms >= 0
      ? Math.round(data.latency_ms) : null;
    const modelSha256 = typeof data.model_sha256 === 'string' && data.model_sha256
      ? data.model_sha256 : null;
    const fen = typeof data.fen === 'string' && data.fen ? data.fen : null;
    const rawError = typeof data.error === 'string' && data.error.trim() ? data.error.trim() : null;

    if (httpStatus === 401) {
      return {
        ok: false,
        legal: false,
        badgeKind: 'error',
        badgeLabel: 'Błąd',
        uci: null,
        latencyMs: null,
        modelSha256: null,
        status: 'unauthorized',
        error: 'Sesja wygasła. Wróć do panelu i zaloguj się ponownie.',
        fen,
      };
    }
    if (httpStatus === 403) {
      return {
        ok: false,
        legal: false,
        badgeKind: 'error',
        badgeLabel: 'Błąd',
        uci: null,
        latencyMs: null,
        modelSha256: null,
        status: 'forbidden',
        error: rawError || 'Odrzucono żądanie spoza dozwolonej domeny.',
        fen,
      };
    }

    const ok = httpStatus >= 200 && httpStatus < 300 && data.ok === true && data.legal === true;
    const isIllegal = data.status === 'illegal_move' || (data.legal === false && uci !== null);
    let badgeKind = 'error';
    let badgeLabel = 'Błąd';
    if (ok) {
      badgeKind = 'legal';
      badgeLabel = 'Legalny';
    } else if (isIllegal) {
      badgeKind = 'illegal';
      badgeLabel = 'Nielegalny';
    }
    const statusCode = typeof data.status === 'string' && data.status
      ? data.status
      : (ok ? 'ok' : (httpStatus === 409 ? 'unavailable' : 'error'));

    return {
      ok,
      legal: ok,
      badgeKind,
      badgeLabel,
      uci,
      latencyMs,
      modelSha256,
      status: statusCode,
      error: ok ? null : (rawError || `Nie udało się wykonać smoke testu (HTTP ${httpStatus}).`),
      fen,
    };
  }

  async function runSmokeTestRequest(workerId, fen, fetchImpl = fetch, timeoutS = SMOKE_TEST_DEFAULT_TIMEOUT_S) {
    try {
      const response = await fetchImpl(SMOKE_TEST_ENDPOINT, {
        method: 'POST',
        credentials: 'same-origin',
        cache: 'no-store',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({
          worker_id: workerId,
          fen,
          timeout_s: timeoutS,
        }),
      });
      const data = await response.json().catch(() => null);
      return normalizeSmokeTestResult(data, response.status);
    } catch (_) {
      return {
        ok: false,
        legal: false,
        badgeKind: 'error',
        badgeLabel: 'Błąd',
        uci: null,
        latencyMs: null,
        modelSha256: null,
        status: 'network_error',
        error: 'Błąd połączenia z serwerem podczas smoke testu.',
        fen: typeof fen === 'string' ? fen : null,
      };
    }
  }

  function renderSmokeTestResult(container, result, doc = document) {
    if (!result) {
      container.hidden = true;
      container.replaceChildren();
      return;
    }
    container.hidden = false;
    const row = doc.createElement('div');
    row.className = 'worker-smoke-result-row';

    const badge = doc.createElement('span');
    badge.className = `worker-smoke-badge worker-smoke-badge--${result.badgeKind}`;
    badge.textContent = result.badgeLabel;

    const moveEl = doc.createElement('span');
    moveEl.className = 'worker-smoke-metric';
    moveEl.textContent = `Ruch: ${result.uci ?? '—'}`;

    const latencyEl = doc.createElement('span');
    latencyEl.className = 'worker-smoke-metric';
    latencyEl.textContent = `Opóźnienie: ${result.latencyMs !== null ? `${result.latencyMs} ms` : '—'}`;

    row.append(badge, moveEl, latencyEl);
    const children = [row];
    if (result.error) {
      const errEl = doc.createElement('p');
      errEl.className = 'worker-smoke-error';
      errEl.textContent = result.error;
      children.push(errEl);
    }
    container.replaceChildren(...children);
  }

  function buildSmokeTest(worker, {fetchImpl = (typeof fetch === 'function' ? fetch : null), doc = document} = {}) {
    const section = doc.createElement('div');
    section.className = 'worker-smoke-test';
    section.dataset.workerSmoke = worker.worker_id;

    const title = doc.createElement('h4');
    title.className = 'worker-subsection-title';
    title.textContent = 'Smoke test FEN';

    const draft = smokeDrafts.get(worker.worker_id) || {presetId: 'start', customFen: ''};

    const controls = doc.createElement('div');
    controls.className = 'worker-smoke-controls';

    const presetSelect = doc.createElement('select');
    presetSelect.className = 'worker-smoke-preset';
    presetSelect.setAttribute('aria-label', `Preset FEN dla ${worker.worker_id}`);
    for (const preset of SMOKE_TEST_PRESETS) {
      const option = doc.createElement('option');
      option.value = preset.id;
      option.textContent = preset.label;
      if (preset.id === draft.presetId) option.selected = true;
      presetSelect.append(option);
    }

    const runButton = doc.createElement('button');
    runButton.type = 'button';
    runButton.className = 'worker-smoke-btn';
    runButton.dataset.smokeRun = worker.worker_id;
    runButton.textContent = 'Smoke test FEN';

    controls.append(presetSelect, runButton);

    const customInput = doc.createElement('input');
    customInput.type = 'text';
    customInput.className = 'worker-smoke-fen';
    customInput.maxLength = 120;
    customInput.placeholder = 'Własny FEN (np. rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1)';
    customInput.setAttribute('aria-label', `Własny FEN dla ${worker.worker_id}`);
    customInput.value = draft.customFen;
    customInput.hidden = draft.presetId !== 'custom';

    const resultBox = doc.createElement('div');
    resultBox.className = 'worker-smoke-result';
    resultBox.setAttribute('role', 'status');
    resultBox.setAttribute('aria-live', 'polite');

    const syncDraft = () => {
      const current = {presetId: presetSelect.value, customFen: customInput.value};
      smokeDrafts.set(worker.worker_id, current);
      customInput.hidden = current.presetId !== 'custom';
    };
    presetSelect.addEventListener('change', syncDraft);
    customInput.addEventListener('input', syncDraft);

    const existingResult = smokeResults.get(worker.worker_id) || null;
    renderSmokeTestResult(resultBox, existingResult, doc);

    let running = false;
    runButton.addEventListener('click', async () => {
      if (running || !fetchImpl) return;
      const fen = resolveSmokeTestFen(presetSelect.value, customInput.value);
      if (!fen) {
        const validationResult = {
          ok: false,
          legal: false,
          badgeKind: 'error',
          badgeLabel: 'Błąd',
          uci: null,
          latencyMs: null,
          modelSha256: null,
          status: 'invalid_request',
          error: 'Wpisz poprawną pozycję FEN przed uruchomieniem testu.',
          fen: null,
        };
        smokeResults.set(worker.worker_id, validationResult);
        renderSmokeTestResult(resultBox, validationResult, doc);
        return;
      }
      running = true;
      runButton.disabled = true;
      runButton.setAttribute('aria-disabled', 'true');
      runButton.textContent = 'Testuję…';
      resultBox.hidden = false;
      const pendingNote = doc.createElement('p');
      pendingNote.className = 'worker-empty-note';
      pendingNote.textContent = 'Trwa smoke test FEN…';
      resultBox.replaceChildren(pendingNote);
      try {
        const result = await runSmokeTestRequest(worker.worker_id, fen, fetchImpl);
        smokeResults.set(worker.worker_id, result);
        renderSmokeTestResult(resultBox, result, doc);
      } finally {
        running = false;
        runButton.disabled = false;
        runButton.removeAttribute('aria-disabled');
        runButton.textContent = 'Smoke test FEN';
      }
    });

    section.append(title, controls, customInput, resultBox);
    return section;
  }

  function deriveReadiness(worker) {
    if (worker.readiness && typeof worker.readiness.status === 'string') {
      return worker.readiness;
    }
    const reasons = [];
    if (worker.credential_status === 'revoked') reasons.push('credential_revoked');
    else if (worker.credential_status === 'expired') reasons.push('credential_expired');
    if (worker.presence === 'stale') reasons.push('heartbeat_stale');
    else if (worker.presence === 'offline') reasons.push('heartbeat_offline');
    else if (worker.presence !== 'online') reasons.push('heartbeat_missing');
    const activeJob = Boolean(worker.assignment?.job_id);
    if (activeJob) reasons.push('active_job');
    else if (worker.durable_state !== 'idle_confirmed') reasons.push('not_idle');
    const eligible = reasons.length === 0;
    return {
      eligible,
      status: eligible ? 'ready' : (activeJob ? 'busy' : 'not_ready'),
      reasons,
    };
  }

  function formatLoadedModel(worker) {
    const loaded = worker.loaded_model;
    const cap = worker.capability;
    if (loaded) {
      const base = loaded.name || loaded.filename || (loaded.sha256 ? `${loaded.sha256.slice(0, 12)}…` : null);
      if (base) return base + (loaded.fresh === false ? ' (nieświeży)' : '');
    }
    if (cap?.reported_model_sha256) {
      return `${cap.reported_model_sha256.slice(0, 12)}…` + (cap.fresh ? '' : ' (nieświeży)');
    }
    return '—';
  }

  function formatTokPerSec(worker, samples) {
    const raw = worker.tokens_per_second ?? samples?.tokens_per_second ?? samples?.tok_per_sec;
    return Number.isFinite(raw) ? formatNumber(raw, ' tok/s') : '—';
  }

  function formatRamKpi(detected, samples) {
    const avail = formatMiB(samples?.system_ram_available_bytes);
    const total = formatMiB(detected?.kernel_memory_total_bytes);
    if (avail && total) return `${avail} / ${total}`;
    return avail || total || '—';
  }

  function formatThermal(samples) {
    const parts = [];
    if (Number.isFinite(samples?.battery_temperature_c)) {
      parts.push(formatNumber(samples.battery_temperature_c, ' °C (bateria)'));
    }
    if (Number.isFinite(samples?.thermal_headroom)) {
      parts.push('nagrzanie ' + Math.round(samples.thermal_headroom * 100) + '%');
    }
    if (Number.isInteger(samples?.thermal_status) && samples.thermal_status in thermalLabels) {
      parts.push(thermalLabels[samples.thermal_status]);
    }
    return parts.join(' · ') || '—';
  }

  function buildKpis(worker) {
    const telemetry = worker.telemetry_ref;
    const enabled = Boolean(telemetry?.enabled);
    const detected = enabled ? telemetry.profile?.payload?.detected : null;
    const samples = enabled ? telemetry.resources?.payload : null;
    const cpu = formatNumber(samples?.system_cpu_busy_percent, '%') ?? '—';
    const battery = formatNumber(samples?.battery_percent, '%') ?? '—';
    const items = [
      ['Załadowany model', formatLoadedModel(worker)],
      ['Prędkość (tok/s)', formatTokPerSec(worker, samples)],
      ['CPU', cpu],
      ['RAM (wolne / razem)', formatRamKpi(detected, samples)],
      ['Bateria', battery],
      ['Temperatura / termika', formatThermal(samples)],
    ];
    const grid = document.createElement('div');
    grid.className = 'worker-kpis';
    for (const [label, value] of items) {
      const box = document.createElement('div');
      box.className = 'worker-kpi';
      const labelEl = document.createElement('span');
      labelEl.className = 'worker-kpi-label';
      labelEl.textContent = label;
      const valueEl = document.createElement('span');
      valueEl.className = 'worker-kpi-value';
      valueEl.textContent = value;
      box.append(labelEl, valueEl);
      grid.append(box);
    }
    return grid;
  }

  function telemetryFields(telemetry) {
    if (!telemetry) return [['Telemetria Android', 'Brak danych']];
    if (!telemetry.enabled) return [['Telemetria Android', 'Brak aktywnej zgody']];
    const profile = telemetry.profile?.payload;
    const resource = telemetry.resources;
    const samples = resource?.payload;
    const declared = profile?.declared;
    const detected = profile?.detected;
    const numeric = (value, suffix) => formatNumber(value, suffix) ?? 'Brak danych';
    const bytes = value => formatMiB(value) ?? 'Brak danych';
    const time = value => Number.isFinite(value) ? formatTime(value / 1000) : 'Brak danych';
    const rows = [
      ['Telemetria Android', resource ? (resource.fresh ? 'Bieżąca próbka' : 'Ostatnia próbka jest nieświeża') : 'Zgoda aktywna, brak próbek'],
      ['Urządzenie (deklaracja)', [declared?.manufacturer, declared?.model].filter(Boolean).join(' ') || 'Brak danych'],
      ['Wersja Androida', declared?.android_release ?? 'Brak danych'],
      ['RAM dostępny dla systemu', bytes(detected?.kernel_memory_total_bytes)],
      ['RAM dostępny w próbce', bytes(samples?.system_ram_available_bytes)],
      ['CPU procesu (względem jednego rdzenia)', numeric(samples?.process_cpu_percent_of_one_core, '%')],
      ['Ładowanie', samples?.charging === true ? 'Tak' : samples?.charging === false ? 'Nie' : 'Brak danych'],
      ['Czas obserwacji', time(resource?.observed_at_ms)],
      ['Czas odbioru przez Arenę', time(resource?.received_at_ms)],
    ];
    if (Number.isFinite(samples?.process_pss_bytes)) {
      rows.splice(5, 0, ['RAM procesu (PSS)', bytes(samples.process_pss_bytes)]);
    }
    if (Number.isFinite(samples?.app_storage_available_bytes)) {
      rows.push(['Wolne miejsce aplikacji', bytes(samples.app_storage_available_bytes)]);
    }
    return rows;
  }

  function buildRecentJobs(worker) {
    const section = document.createElement('div');
    section.className = 'worker-recent-jobs';
    const title = document.createElement('h4');
    title.className = 'worker-subsection-title';
    title.textContent = 'Ostatnie zadania';
    section.append(title);

    const jobs = Array.isArray(worker.recent_jobs) ? worker.recent_jobs : [];
    if (!jobs.length) {
      const empty = document.createElement('p');
      empty.className = 'worker-empty-note';
      empty.textContent = 'Brak ostatnich zadań.';
      section.append(empty);
      return section;
    }

    const list = document.createElement('div');
    list.className = 'worker-job-list';
    for (const job of jobs) {
      const row = document.createElement('div');
      row.className = 'worker-job-row';
      const idEl = document.createElement('span');
      idEl.className = 'worker-job-id';
      idEl.textContent = job.job_id ?? '—';

      const statusKey = job.status in jobStatuses ? job.status : 'error';
      const statusEl = document.createElement('span');
      statusEl.className = `worker-job-status worker-job-status--${statusKey}`;
      statusEl.textContent = jobStatuses[statusKey] ?? String(job.status ?? '—');

      const metaEl = document.createElement('span');
      metaEl.className = 'worker-job-meta';
      const parts = [formatDuration(job.duration_ms)];
      if (Number.isFinite(job.moves)) parts.push(`ruchy: ${job.moves}`);
      if (Number.isFinite(job.finished_at)) parts.push(formatTime(job.finished_at));
      metaEl.textContent = parts.join(' · ');

      row.append(idEl, statusEl, metaEl);
      list.append(row);
    }
    section.append(list);
    return section;
  }

  // #375: observational update history. Only confirmed_after_restart with a
  // Package Manager observation is success; a missing event is a gap.
  const updateStates = {
    succeeded: 'Zainstalowano (potwierdzone po restarcie)',
    failed: 'Nieudana',
    cancelled: 'Anulowana',
    in_progress: 'W toku',
    unknown: 'Brak nowych zdarzeń (stan nieznany)',
  };
  const updatePhases = {
    download_started: 'pobieranie rozpoczęte',
    downloaded: 'APK pobrany',
    verified: 'podpis i wersja zgodne',
    awaiting_consent: 'czeka na zgodę Androida',
    install_submitted: 'przekazano do instalatora',
    confirmed_after_restart: 'potwierdzone po restarcie',
    failed: 'błąd',
    cancelled: 'anulowano',
  };
  const updateReasons = {
    download_error: 'błąd pobierania',
    checksum_mismatch: 'niezgodna suma kontrolna',
    signature_mismatch: 'niezgodny podpis lub pakiet',
    package_mismatch: 'niezgodny pakiet',
    version_mismatch: 'niezgodna wersja',
    system_rejected: 'odrzucone przez Androida',
    storage_error: 'błąd zapisu',
    restart_mismatch: 'po restarcie inna wersja',
    user_cancelled: 'anulowane przez użytkownika',
    consent_declined: 'brak zgody w Androidzie',
    superseded: 'zastąpione nowszą operacją',
    unknown: 'przyczyna nieznana',
  };
  const UPDATE_HISTORY_SHOWN = 5;

  function buildUpdateHistory(operations) {
    const section = document.createElement('section');
    section.className = 'worker-update-history';
    const heading = document.createElement('h4');
    heading.textContent = 'Historia aktualizacji';
    section.append(heading);
    if (operations === null) {
      const note = document.createElement('p');
      note.textContent = 'Odczyt historii aktualizacji jest niedostępny.';
      section.append(note);
      return section;
    }
    if (!operations?.length) {
      const note = document.createElement('p');
      note.textContent = 'Brak zgłoszonych aktualizacji. Aplikacja wysyła historię od wersji 0.1.6.';
      section.append(note);
      return section;
    }
    // Plain rows, not <li>: one list item per worker card (E2E contract).
    const list = document.createElement('div');
    list.className = 'worker-update-list';
    for (const operation of operations.slice(0, UPDATE_HISTORY_SHOWN)) {
      const row = document.createElement('div');
      row.className = 'worker-update-row';
      row.dataset.state = operation.state in updateStates ? operation.state : 'unknown';
      const codes = `${operation.previous_version_code ?? '?'} → ${operation.target_version_code ?? '?'}`;
      const phase = updatePhases[operation.last_phase] ?? operation.last_phase;
      const reason = operation.reason_code ? ` (${updateReasons[operation.reason_code] ?? operation.reason_code})` : '';
      const parts = [
        formatTime(operation.last_observed_at),
        `versionCode ${codes}`,
        `${updateStates[operation.state] ?? updateStates.unknown}: ${phase}${reason}`,
      ];
      if (operation.gap) parts.push('brak części zdarzeń');
      row.textContent = parts.join(' · ');
      list.append(row);
    }
    section.append(list);
    return section;
  }

  const RELEASE_FEED_ENDPOINT = '/api/android-worker/release-candidates/v1';
  const feedChannels = {latest: 'Latest', 'pre-release': 'Pre-release'};

  const TEST_APP_CODE_BASE = 2000000;

  // Informational only (#375): compares the reported versionCode with the newest
  // verified publication of the Worker's own channel. Never authorises installs.
  function deriveReleaseStatus(version, feed, nowSeconds = Date.now() / 1000) {
    const unknown = text => ({state: 'unknown', text});
    if (!feed || feed.state !== 'verified' || !Array.isArray(feed.candidates)
      || !Number.isFinite(feed.expires_at) || nowSeconds >= feed.expires_at) {
      return unknown('Nieznany: brak zweryfikowanej listy wydań');
    }
    if (!version) return unknown('Nieznany: brak raportu wersji');
    const channel = feedChannels[version.selected_channel];
    if (!channel) return unknown('Nieznany: brak wybranego kanału');
    const code = version.installed_version_code;
    if (version.evidence_kind === 'declared' && code == null) {
      // Desktop Workers (Windows, Linux) only declare their app version.
      return unknown('Nieznany: wersja zgłoszona przez aplikację, bez kodu APK do porównania');
    }
    if (version.evidence_kind !== 'package_manager' || !Number.isSafeInteger(code) || code <= 0) {
      return unknown('Nieznany: brak kodu wersji z Package Managera');
    }
    // Test app builds number from 2000001 (scripts/qwen4_test_receiver.py).
    if (code > TEST_APP_CODE_BASE) {
      return unknown(`Aplikacja testowa (kod ${code}), nie porównywana z wydaniami`);
    }
    let newest = null;
    for (const candidate of feed.candidates) {
      if (candidate?.channel !== channel || !Number.isSafeInteger(candidate.version_code)) continue;
      if (!newest || candidate.version_code > newest.version_code) newest = candidate;
    }
    if (!newest) return unknown(`Nieznany: brak wydań w kanale ${channel}`);
    const release = `${newest.version_name} (kod ${newest.version_code})`;
    const stale = version.stale ? ' Raport wersji jest nieświeży.' : '';
    if (code >= newest.version_code) {
      return {state: version.stale ? 'stale' : 'current', text: `Aktualna, najnowsze w kanale: ${release}.${stale}`};
    }
    return {state: version.stale ? 'stale' : 'outdated', text: `Dostępna nowsza wersja: ${release}.${stale}`};
  }

  // Buttons exist only after worker-credential-admin.js confirmed an ADMIN session.
  function buildAdminActions(workerId) {
    const actions = typeof window !== 'undefined' ? window.ArenaWorkerActions : null;
    const list = actions ? actions.list() : [];
    if (!list.length) return null;
    const box = document.createElement('div');
    box.className = 'worker-card-actions';
    for (const {key, label} of list) {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'secondary';
      button.textContent = label;
      button.addEventListener('click', () => actions.open(key, workerId));
      box.append(button);
    }
    return box;
  }

  function workerCard(worker, version, updateOperations = null, releaseFeed = null) {
    const readiness = deriveReadiness(worker);
    const readinessKey = readiness.status in readinessLabels ? readiness.status : 'not_ready';
    const card = document.createElement('li');
    card.className = 'worker-card';
    card.dataset.workerId = worker.worker_id;
    card.dataset.presence = worker.presence ?? 'unknown';
    card.dataset.readiness = readinessKey;

    const header = document.createElement('div');
    header.className = 'worker-card-header';
    const heading = document.createElement('h3');
    heading.textContent = typeof worker.label === 'string' && worker.label ? worker.label : worker.worker_id;
    if (heading.textContent !== worker.worker_id) heading.title = worker.worker_id;
    const badge = document.createElement('span');
    badge.className = `worker-badge worker-badge--${readinessKey.replace('_', '-')}`;
    badge.textContent = readinessLabels[readinessKey];
    // Admin: the status badge opens the actions for this Worker (#914).
    const adminActions = buildAdminActions(worker.worker_id);
    if (adminActions) {
      const menu = document.createElement('details');
      menu.className = 'worker-status-menu';
      const summary = document.createElement('summary');
      summary.className = badge.className;
      summary.textContent = `${badge.textContent} ▾`;
      menu.append(summary, adminActions);
      header.append(heading, menu);
    } else {
      header.append(heading, badge);
    }

    const kpis = buildKpis(worker);
    const smokeTest = buildSmokeTest(worker);

    const details = document.createElement('dl');
    const releaseStatus = deriveReleaseStatus(version, releaseFeed);
    card.dataset.releaseStatus = releaseStatus.state;
    const capability = worker.capability;
    const reasonSummary = readiness.eligible
      ? 'Gotowy do przydziału'
      : (readiness.reasons?.length
        ? readiness.reasons.map(code => readinessReasons[code] ?? code).join(', ')
        : 'Niegotowy do przydziału');
    const fields = [
      ['Gotowość (szczegóły)', reasonSummary],
      ['Obecność', presence[worker.presence] ?? 'Brak danych'],
      ['Ostatni sygnał', formatTime(worker.last_signal_at ?? worker.heartbeat_at)],
      ['Poświadczenia', credentials[worker.credential_status] ?? 'Brak danych'],
      ['Stan koordynatora', safety[worker.durable_state] ?? 'Nieznany'],
      ['Aktywny przydział', worker.assignment?.job_id ?? 'Brak potwierdzonego przydziału'],
    ];
    if (Number.isFinite(worker.active_job?.deadline)) {
      fields.push(['Limit czasu przydziału', formatTime(worker.active_job.deadline)]);
    }
    fields.push(
      ['Zgłoszony alias modelu', capability
        ? capability.reported_model_sha256 + (capability.fresh ? '' : ' (nieświeży)')
        : 'Brak danych'],
      ['Wersja aplikacji', version ? version.app_version + (version.stale ? ' (nieświeży raport)' : '') : 'Brak danych'],
      ['Kod wersji APK', version?.installed_version_code ?? 'Brak danych'],
      ['Wybrany kanał', channels[version?.selected_channel] ?? 'Brak danych'],
      ['Stan aktualności', releaseStatus.text],
      ['Źródło obserwacji', evidence[version?.evidence_kind] ?? 'Brak danych'],
      ['Raport odebrano', formatTime(version?.received_at)],
      ...telemetryFields(worker.telemetry_ref),
    );
    for (const [label, value] of fields) {
      const row = document.createElement('div');
      const term = document.createElement('dt');
      const description = document.createElement('dd');
      term.textContent = label;
      description.textContent = value;
      row.append(term, description);
      details.append(row);
    }

    const recentJobs = buildRecentJobs(worker);
    card.append(header, kpis, smokeTest, details, recentJobs, buildUpdateHistory(updateOperations));
    return card;
  }

  function renderSummary(workers) {
    if (!summary) return;
    if (!workers.length) {
      summary.replaceChildren();
      return;
    }
    let ready = 0;
    let busy = 0;
    let online = 0;
    for (const worker of workers) {
      const readiness = deriveReadiness(worker);
      if (readiness.status === 'ready') ready += 1;
      else if (readiness.status === 'busy') busy += 1;
      if (worker.presence === 'online') online += 1;
    }
    const pills = [
      `Gotowe: ${ready}`,
      `Zajęte: ${busy}`,
      `Online: ${online}`,
      `Łącznie: ${workers.length}`,
    ];
    summary.replaceChildren(...pills.map(text => {
      const span = document.createElement('span');
      span.className = 'worker-summary-pill';
      span.textContent = text;
      return span;
    }));
  }

  async function fetchVersions() {
    const response = await fetch('/api/remote-workers/versions', readOptions);
    if (!response.ok) throw new Error(String(response.status));
    const data = await response.json();
    return new Map(data.versions.map(version => [version.worker_id, version]));
  }

  async function fetchUpdateHistory() {
    const response = await fetch('/api/remote-workers/update-history', readOptions);
    if (!response.ok) throw new Error(String(response.status));
    const data = await response.json();
    if (!Array.isArray(data.workers)) throw new Error('invalid');
    return new Map(data.workers.map(entry => [entry.worker_id, Array.isArray(entry.operations) ? entry.operations : []]));
  }

  async function fetchReleaseFeed() {
    const response = await fetch(RELEASE_FEED_ENDPOINT, readOptions);
    const data = await response.json();
    return data && typeof data === 'object' ? data : null;
  }

  let loading = false;
  async function loadRegistry() {
    if (loading || !registry || !status || !refresh) return;
    loading = true;
    refresh.setAttribute('aria-disabled', 'true');
    status.textContent = 'Odczytuję rejestr…';
    try {
      const response = await fetch('/api/remote-workers/registry', readOptions);
      if (!response.ok) throw new Error(String(response.status));
      const data = await response.json();
      const [versions, history, releaseFeed] = data.workers.length
        ? await Promise.all([fetchVersions().catch(() => null), fetchUpdateHistory().catch(() => null),
          fetchReleaseFeed().catch(() => null)])
        : [new Map(), new Map(), null];
      renderSummary(data.workers);
      registry.replaceChildren(...data.workers.map(worker => workerCard(
        worker, versions?.get(worker.worker_id),
        history === null ? null : (history.get(worker.worker_id) ?? []), releaseFeed)));
      status.textContent = data.workers.length
        ? `Urządzenia: ${data.workers.length}. Stan na ${formatTime(data.observed_at)}.`
          + (versions === null ? ' Odczyt raportów wersji jest niedostępny.' : '')
        : 'Brak zarejestrowanych urządzeń.';
    } catch (error) {
      renderSummary([]);
      registry.replaceChildren();
      smokeResults.clear();
      status.textContent = error.message === '401'
        ? 'Sesja wygasła. Wróć do panelu i zaloguj się ponownie.'
        : 'Nie udało się odczytać rejestru. Spróbuj odświeżyć.';
    } finally {
      loading = false;
      refresh.removeAttribute('aria-disabled');
    }
  }

  if (refresh && registry && status) {
    refresh.addEventListener('click', loadRegistry);
    loadRegistry();
  }

  const api = Object.freeze({
    SMOKE_TEST_PRESETS,
    SMOKE_TEST_ENDPOINT,
    resolveSmokeTestFen,
    normalizeSmokeTestResult,
    runSmokeTestRequest,
    renderSmokeTestResult,
    buildSmokeTest,
    deriveReadiness,
    buildUpdateHistory,
    deriveReleaseStatus,
    RELEASE_FEED_ENDPOINT,
    resetSmokeState: () => {
      smokeResults.clear();
      smokeDrafts.clear();
    },
  });

  if (typeof window !== 'undefined') {
    window.ArenaRemoteWorkers = api;
  }
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  }
})();
