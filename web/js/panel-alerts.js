/* Issue #659: Client-side operational alerts for worker disconnects, error streaks, and tournament completion. */
(() => {
  'use strict';

  const STORAGE_KEY_MUTED = 'arena.panel-alerts.muted';
  const DEFAULT_ERROR_STREAK_THRESHOLD = 3;
  const DEFAULT_MAX_ALERTS = 50;
  const MAX_TRACKED_EVENT_KEYS = 500;
  const BACKGROUND_WORKERS_MS = 30000;

  const ACTIVE_WORKER_STATES = new Set([
    'online', 'busy', 'idle', 'ready', 'active', 'connected', 'running'
  ]);
  const OFFLINE_WORKER_STATES = new Set([
    'offline', 'disconnected', 'unreachable', 'lost', 'down', 'dead'
  ]);
  const OBSERVED_TOURNAMENT_STATES = new Set([
    'running', 'in_progress', 'queued', 'active', 'started'
  ]);
  const COMPLETED_TOURNAMENT_STATES = new Set([
    'completed', 'finished'
  ]);
  const NEUTRAL_LIVE_STAGES = new Set([
    'generating', 'model_loading', 'model_ready', 'storage_check',
    'model_downloading', 'model_verifying', 'model_asset_ready',
    'heartbeat', 'status', 'idle'
  ]);
  const ERROR_LIVE_STAGES = new Set([
    'retrying', 'model_watchdog_error', 'game_failed', 'timeout',
    'illegal_move', 'illegal_uci', 'fallback', 'parse_error', 'invalid_move'
  ]);
  const ERROR_PATTERN = /\b(timeout|timed[_\s-]?out|illegal|illegal_uci|illegal_move|invalid_move|fallback|parse_error)\b|nielegaln|niepoprawn|limit czasu|przekroczono czas|zastępcz/i;

  function firstNonEmptyString(...values) {
    for (const value of values) {
      if (typeof value === 'string') {
        const trimmed = value.trim();
        if (trimmed) return trimmed;
      }
    }
    return '';
  }

  function lowerString(value) {
    return typeof value === 'string' ? value.trim().toLowerCase() : '';
  }

  function normalizeWorkerState(worker) {
    if (!worker || typeof worker !== 'object') return 'unknown';
    const primary = [
      lowerString(worker.presence),
      lowerString(worker.status),
      lowerString(worker.state)
    ].filter(Boolean);
    for (const token of primary) {
      if (OFFLINE_WORKER_STATES.has(token)) return 'offline';
    }
    for (const token of primary) {
      if (ACTIVE_WORKER_STATES.has(token)) return 'online';
    }
    const readinessStatus = lowerString(worker.readiness && worker.readiness.status);
    if (ACTIVE_WORKER_STATES.has(readinessStatus)) return 'online';
    if (worker.online === false) return 'offline';
    if (worker.online === true) return 'online';
    return 'unknown';
  }

  function isErrorStreakEvent(event) {
    if (!event) return false;
    if (typeof event === 'string') return ERROR_PATTERN.test(event);
    if (typeof event !== 'object') return false;
    if (event.timeout === true || event.illegal === true || event.fallback === true || event.is_fallback === true) {
      return true;
    }
    const tokens = [
      lowerString(event.stage),
      lowerString(event.type),
      lowerString(event.kind),
      lowerString(event.classification),
      lowerString(event.status)
    ].filter(Boolean);
    for (const token of tokens) {
      if (ERROR_LIVE_STAGES.has(token)) return true;
    }
    const textFields = [
      event.stage,
      event.type,
      event.kind,
      event.classification,
      event.status,
      event.reason,
      event.failure_reason,
      event.error,
      event.message,
      event.illegal_move
    ];
    for (const field of textFields) {
      if (typeof field === 'string' && field.trim() && ERROR_PATTERN.test(field)) {
        return true;
      }
    }
    return false;
  }

  function classifyErrorCategory(event) {
    const raw = typeof event === 'string'
      ? event
      : [
          event && event.type,
          event && event.kind,
          event && event.classification,
          event && event.stage,
          event && event.reason,
          event && event.failure_reason,
          event && event.error,
          event && event.message
        ].filter(x => typeof x === 'string').join(' ');
    if ((event && event.timeout === true) || /timeout|timed[_\s-]?out|limit czasu|przekroczono czas/i.test(raw)) {
      return 'timeout';
    }
    if ((event && event.fallback === true) || (event && event.is_fallback === true) || /fallback|zastępcz/i.test(raw)) {
      return 'fallback';
    }
    if ((event && event.illegal === true) || /illegal|nielegaln|niepoprawn|invalid_move/i.test(raw)) {
      return 'nielegalny ruch';
    }
    return 'błąd ruchu';
  }

  function classifyLiveEvent(event) {
    if (!event) return 'neutral';
    if (isErrorStreakEvent(event)) return 'error';
    if (typeof event === 'object') {
      const stage = lowerString(event.stage || event.type || event.kind);
      if (stage && NEUTRAL_LIVE_STAGES.has(stage) && !event.error && !event.failure_reason) {
        return 'neutral';
      }
    }
    return 'reset';
  }

  function parseTimestamp(value) {
    if (typeof value === 'number' && Number.isFinite(value)) return value;
    if (typeof value === 'string' && value.trim()) {
      const parsed = Date.parse(value);
      if (Number.isFinite(parsed)) return parsed;
    }
    return null;
  }

  function orderChronologically(events) {
    if (!Array.isArray(events) || events.length < 2) return Array.isArray(events) ? events : [];
    let firstTs = null;
    let lastTs = null;
    for (let i = 0; i < events.length; i += 1) {
      const ev = events[i];
      if (ev && typeof ev === 'object') {
        const ts = parseTimestamp(ev.at ?? ev.timestamp ?? ev.ts ?? ev.updated_at);
        if (ts !== null) {
          firstTs = ts;
          break;
        }
      }
    }
    for (let i = events.length - 1; i >= 0; i -= 1) {
      const ev = events[i];
      if (ev && typeof ev === 'object') {
        const ts = parseTimestamp(ev.at ?? ev.timestamp ?? ev.ts ?? ev.updated_at);
        if (ts !== null) {
          lastTs = ts;
          break;
        }
      }
    }
    if (firstTs !== null && lastTs !== null && firstTs > lastTs) {
      return events.slice().reverse();
    }
    return events;
  }

  function scopeFromObject(obj) {
    if (!obj || typeof obj !== 'object') return '';
    if (obj.game_id != null && obj.game_id !== '') return 'game:' + String(obj.game_id);
    if (obj.pairing_id != null && obj.pairing_id !== '') return 'pairing:' + String(obj.pairing_id);
    if (obj.tournament_id != null && obj.tournament_id !== '') return 'tournament:' + String(obj.tournament_id);
    return '';
  }

  function eventFingerprint(ev, index, scope) {
    if (typeof ev === 'string') {
      return 'str:' + scope + ':' + String(index) + ':' + ev;
    }
    if (!ev || typeof ev !== 'object') {
      return 'raw:' + scope + ':' + String(index);
    }
    const explicitId = firstNonEmptyString(
      ev.event_id != null ? String(ev.event_id) : '',
      ev.id != null ? String(ev.id) : ''
    );
    if (explicitId) return 'id:' + scope + ':' + explicitId;
    const ts = ev.at ?? ev.timestamp ?? ev.ts ?? ev.updated_at;
    const stage = firstNonEmptyString(ev.stage, ev.type, ev.kind, ev.classification, ev.status);
    const msg = firstNonEmptyString(ev.message, ev.error, ev.failure_reason, ev.reason);
    const model = firstNonEmptyString(ev.model);
    if (ts != null && ts !== '') {
      return 'ts:' + scope + ':' + String(ts) + ':' + stage + ':' + model + ':' + msg;
    }
    return 'idx:' + scope + ':' + String(index) + ':' + stage + ':' + model + ':' + msg;
  }

  function extractChampion(tournament) {
    if (!tournament || typeof tournament !== 'object') return '';
    const direct = firstNonEmptyString(
      tournament.champion_name,
      tournament.winner_name,
      typeof tournament.champion === 'string' ? tournament.champion : '',
      typeof tournament.winner === 'string' ? tournament.winner : ''
    );
    if (direct) return direct;
    if (tournament.champion && typeof tournament.champion === 'object') {
      const nested = firstNonEmptyString(tournament.champion.name, tournament.champion.model, tournament.champion.label);
      if (nested) return nested;
    }
    if (tournament.winner && typeof tournament.winner === 'object') {
      const nested = firstNonEmptyString(tournament.winner.name, tournament.winner.model, tournament.winner.label);
      if (nested) return nested;
    }
    return '';
  }

  function normalizeTournamentsPayload(payload) {
    if (!payload) return null;
    if (Array.isArray(payload)) return payload;
    if (typeof payload !== 'object') return null;
    if (Array.isArray(payload.tournaments)) return payload.tournaments;
    if (payload.tournament && typeof payload.tournament === 'object') {
      return [{
        ...payload.tournament,
        champion: payload.champion !== undefined ? payload.champion : payload.tournament.champion,
        champion_name: payload.champion_name !== undefined ? payload.champion_name : payload.tournament.champion_name
      }];
    }
    return null;
  }

  function createAlertMonitor(options = {}) {
    const thresholdRaw = Number(options.errorStreakThreshold);
    const errorStreakThreshold = Number.isInteger(thresholdRaw) && thresholdRaw >= 1
      ? thresholdRaw
      : DEFAULT_ERROR_STREAK_THRESHOLD;
    const maxAlertsRaw = Number(options.maxAlerts);
    const maxAlerts = Number.isInteger(maxAlertsRaw) && maxAlertsRaw >= 1
      ? maxAlertsRaw
      : DEFAULT_MAX_ALERTS;
    const onChange = typeof options.onChange === 'function' ? options.onChange : null;
    const onAlert = typeof options.onAlert === 'function' ? options.onAlert : null;

    let muted = Boolean(options.muted);
    let nextAlertSeq = 1;
    let alerts = [];
    const workerStates = new Map();
    const tournamentStates = new Map();
    const alertedStreakKeys = new Set();
    let incrementalScope = '';
    let incrementalStreak = [];
    let lastIncrementalFp = '';

    function rememberStreakKeys(keys) {
      for (const key of keys) {
        alertedStreakKeys.add(key);
      }
      if (alertedStreakKeys.size > MAX_TRACKED_EVENT_KEYS) {
        const overflow = alertedStreakKeys.size - MAX_TRACKED_EVENT_KEYS;
        let removed = 0;
        for (const key of alertedStreakKeys) {
          alertedStreakKeys.delete(key);
          removed += 1;
          if (removed >= overflow) break;
        }
      }
    }

    function notifyChange(reason) {
      if (onChange) {
        try {
          onChange({ reason, alerts: getAlerts(), muted });
        } catch (_err) {
          // Listener errors must never disrupt monitoring.
        }
      }
    }

    function pushAlert(entry, now) {
      if (muted) return null;
      const timestamp = typeof now === 'number' && Number.isFinite(now) ? now : Date.now();
      const alert = {
        id: 'alert-' + String(nextAlertSeq++),
        type: entry.type,
        severity: entry.severity || 'info',
        title: String(entry.title || ''),
        detail: String(entry.detail || ''),
        timestamp,
        meta: entry.meta || {}
      };
      alerts.unshift(alert);
      if (alerts.length > maxAlerts) {
        alerts = alerts.slice(0, maxAlerts);
      }
      if (onAlert) {
        try {
          onAlert(alert);
        } catch (_err) {
          // Listener errors must never disrupt monitoring.
        }
      }
      return alert;
    }

    function ingestWorkers(payload, now) {
      const list = Array.isArray(payload)
        ? payload
        : (payload && typeof payload === 'object' && Array.isArray(payload.workers) ? payload.workers : null);
      if (list === null) return [];

      const emitted = [];
      const seenIds = new Set();

      for (const item of list) {
        if (!item || typeof item !== 'object') continue;
        const id = firstNonEmptyString(
          item.worker_id != null ? String(item.worker_id) : '',
          item.id != null ? String(item.id) : '',
          item.name
        );
        if (!id) continue;
        seenIds.add(id);

        const label = firstNonEmptyString(item.name, item.label, item.worker_id, item.id) || id;
        const rawState = firstNonEmptyString(
          item.presence,
          item.status,
          item.state,
          item.readiness && item.readiness.status
        ) || (item.online === true ? 'online' : item.online === false ? 'offline' : 'unknown');
        const normalized = normalizeWorkerState(item);
        const prev = workerStates.get(id);

        if (normalized === 'online') {
          workerStates.set(id, {
            state: 'online',
            rawState,
            label,
            wasActive: true,
            alertedDisconnect: false
          });
        } else if (normalized === 'offline') {
          if (prev && prev.wasActive && !prev.alertedDisconnect) {
            const alert = pushAlert({
              type: 'worker_disconnect',
              severity: 'error',
              title: 'Rozłączono Remote Workera: ' + label,
              detail: 'Worker ' + label + ' przeszedł ze stanu ' + prev.rawState + ' na ' + rawState + '.',
              meta: { workerId: id, label, previousState: prev.rawState, state: rawState, reason: 'status_change' }
            }, now);
            if (alert) emitted.push(alert);
            workerStates.set(id, {
              state: 'offline',
              rawState,
              label,
              wasActive: false,
              alertedDisconnect: true
            });
          } else {
            workerStates.set(id, {
              state: 'offline',
              rawState,
              label,
              wasActive: false,
              alertedDisconnect: Boolean(prev && prev.alertedDisconnect)
            });
          }
        } else {
          workerStates.set(id, {
            state: 'unknown',
            rawState,
            label,
            wasActive: Boolean(prev && prev.wasActive),
            alertedDisconnect: Boolean(prev && prev.alertedDisconnect)
          });
        }
      }

      for (const [id, prev] of workerStates.entries()) {
        if (!seenIds.has(id) && prev.wasActive && !prev.alertedDisconnect) {
          const alert = pushAlert({
            type: 'worker_disconnect',
            severity: 'error',
            title: 'Rozłączono Remote Workera: ' + prev.label,
            detail: 'Worker ' + prev.label + ' zniknął z aktywnego rejestru (poprzednio: ' + prev.rawState + ').',
            meta: { workerId: id, label: prev.label, previousState: prev.rawState, state: 'missing', reason: 'disappeared' }
          }, now);
          if (alert) emitted.push(alert);
          workerStates.set(id, {
            ...prev,
            state: 'missing',
            rawState: 'missing',
            wasActive: false,
            alertedDisconnect: true
          });
        }
      }

      if (emitted.length) notifyChange('worker_disconnect');
      return emitted;
    }

    function evaluateStreakRun(run, scope, fallbackModel, now, emitted) {
      if (run.length < errorStreakThreshold) return;
      const keys = run.map(item => item.fp);
      const alreadyAlerted = keys.some(key => alertedStreakKeys.has(key));
      rememberStreakKeys(keys);
      if (alreadyAlerted) return;

      const categories = [];
      for (const item of run) {
        const cat = classifyErrorCategory(item.ev);
        if (!categories.includes(cat)) categories.push(cat);
      }
      const lastEv = run[run.length - 1].ev;
      const model = firstNonEmptyString(
        lastEv && typeof lastEv === 'object' ? lastEv.model : '',
        fallbackModel
      );
      const parts = ['Wykryto ' + String(run.length) + ' kolejnych zdarzeń (' + categories.join(', ') + ').'];
      if (model) parts.push('Model: ' + model + '.');
      if (scope && scope !== 'default') parts.push('Kontekst: ' + scope + '.');

      const alert = pushAlert({
        type: 'error_streak',
        severity: 'warning',
        title: 'Seria błędów ruchów (' + String(run.length) + '×)',
        detail: parts.join(' '),
        meta: {
          count: run.length,
          threshold: errorStreakThreshold,
          categories,
          model: model || null,
          scope
        }
      }, now);
      if (alert) emitted.push(alert);
    }

    function ingestLive(payload, now) {
      if (!payload || typeof payload !== 'object') return [];
      const emitted = [];
      const defaultScope = scopeFromObject(payload) || 'default';
      const payloadModel = firstNonEmptyString(payload.model);

      if (Array.isArray(payload.events) && payload.events.length > 0) {
        const ordered = orderChronologically(payload.events);
        let run = [];
        let runScope = defaultScope;

        for (let i = 0; i < ordered.length; i += 1) {
          const ev = ordered[i];
          const evScope = scopeFromObject(ev) || defaultScope;
          if (evScope !== runScope) {
            evaluateStreakRun(run, runScope, payloadModel, now, emitted);
            run = [];
            runScope = evScope;
          }
          const kind = classifyLiveEvent(ev);
          if (kind === 'error') {
            run.push({ ev, fp: eventFingerprint(ev, i, evScope) });
            if (run.length >= errorStreakThreshold) {
              evaluateStreakRun(run, runScope, payloadModel, now, emitted);
            }
          } else if (kind === 'reset') {
            run = [];
          }
        }
        evaluateStreakRun(run, runScope, payloadModel, now, emitted);
      } else if (Array.isArray(payload.moves) && payload.moves.length > 0) {
        let run = [];
        for (let i = 0; i < payload.moves.length; i += 1) {
          const mv = payload.moves[i];
          if (isErrorStreakEvent(mv)) {
            const ply = mv && mv.ply != null ? String(mv.ply) : String(i + 1);
            run.push({ ev: mv, fp: 'move:' + defaultScope + ':' + ply });
            if (run.length >= errorStreakThreshold) {
              evaluateStreakRun(run, defaultScope, payloadModel, now, emitted);
            }
          } else {
            run = [];
          }
        }
      } else if (
        payload.stage || payload.type || payload.kind || payload.error || payload.failure_reason
      ) {
        const fp = eventFingerprint(payload, null, defaultScope);
        if (fp !== lastIncrementalFp) {
          lastIncrementalFp = fp;
          if (defaultScope !== incrementalScope) {
            incrementalStreak = [];
            incrementalScope = defaultScope;
          }
          const kind = classifyLiveEvent(payload);
          if (kind === 'error') {
            incrementalStreak.push({ ev: payload, fp });
            if (incrementalStreak.length >= errorStreakThreshold) {
              evaluateStreakRun(incrementalStreak, defaultScope, payloadModel, now, emitted);
            }
          } else if (kind === 'reset') {
            incrementalStreak = [];
          }
        }
      }

      if (emitted.length) notifyChange('error_streak');
      return emitted;
    }

    function ingestTournaments(payload, now) {
      const list = normalizeTournamentsPayload(payload);
      if (list === null) return [];

      const emitted = [];
      for (const item of list) {
        if (!item || typeof item !== 'object') continue;
        const id = firstNonEmptyString(
          item.id != null ? String(item.id) : '',
          item.tournament_id != null ? String(item.tournament_id) : '',
          item.name
        );
        if (!id) continue;

        const name = firstNonEmptyString(item.name, item.title) || ('Turniej #' + id);
        const status = lowerString(item.status || item.state);
        const champion = extractChampion(item);
        const prev = tournamentStates.get(id);

        if (OBSERVED_TOURNAMENT_STATES.has(status)) {
          tournamentStates.set(id, {
            status,
            name,
            wasObservedActive: true,
            alertedCompleted: false
          });
        } else if (COMPLETED_TOURNAMENT_STATES.has(status)) {
          if (prev && prev.wasObservedActive && !prev.alertedCompleted) {
            const detail = champion
              ? 'Mistrz turnieju: ' + champion + '.'
              : 'Turniej zakończył wszystkie zaplanowane partie.';
            const alert = pushAlert({
              type: 'tournament_completed',
              severity: 'success',
              title: 'Zakończono turniej: ' + name,
              detail,
              meta: {
                tournamentId: id,
                name,
                champion: champion || null,
                previousStatus: prev.status,
                status
              }
            }, now);
            if (alert) emitted.push(alert);
            tournamentStates.set(id, {
              status,
              name,
              wasObservedActive: false,
              alertedCompleted: true
            });
          } else {
            tournamentStates.set(id, {
              status,
              name,
              wasObservedActive: false,
              alertedCompleted: Boolean(prev && prev.alertedCompleted)
            });
          }
        } else if (status) {
          tournamentStates.set(id, {
            status,
            name,
            wasObservedActive: false,
            alertedCompleted: Boolean(prev && prev.alertedCompleted)
          });
        }
      }

      if (emitted.length) notifyChange('tournament_completed');
      return emitted;
    }

    function getAlerts() {
      return alerts.slice();
    }

    function getCount() {
      return alerts.length;
    }

    function isMuted() {
      return muted;
    }

    function setMuted(next) {
      const value = Boolean(next);
      if (muted !== value) {
        muted = value;
        notifyChange('mute');
      }
      return muted;
    }

    function toggleMute() {
      return setMuted(!muted);
    }

    function dismiss(id) {
      const before = alerts.length;
      alerts = alerts.filter(item => item.id !== id);
      if (alerts.length !== before) {
        notifyChange('dismiss');
        return true;
      }
      return false;
    }

    function clear() {
      const count = alerts.length;
      if (count > 0) {
        alerts = [];
        notifyChange('clear');
      }
      return count;
    }

    function reset() {
      alerts = [];
      workerStates.clear();
      tournamentStates.clear();
      alertedStreakKeys.clear();
      incrementalScope = '';
      incrementalStreak = [];
      lastIncrementalFp = '';
      notifyChange('reset');
    }

    return Object.freeze({
      errorStreakThreshold,
      maxAlerts,
      ingestWorkers,
      ingestLive,
      ingestTournaments,
      getAlerts,
      getCount,
      isMuted,
      setMuted,
      toggleMute,
      dismiss,
      clear,
      reset
    });
  }

  function classifyWatchedRequest(input, init, baseOrigin) {
    const method = (init && init.method) || (input && typeof input === 'object' && input.method) || 'GET';
    if (String(method).toUpperCase() !== 'GET') return null;

    let rawUrl = '';
    if (typeof input === 'string') rawUrl = input;
    else if (input && typeof input === 'object' && typeof input.url === 'string') rawUrl = input.url;
    else if (input && typeof input.href === 'string') rawUrl = input.href;
    if (!rawUrl) return null;

    let pathname = '';
    try {
      const parsed = new URL(rawUrl, baseOrigin || 'http://localhost');
      pathname = parsed.pathname;
    } catch (_err) {
      pathname = rawUrl.split('?')[0];
    }

    if (pathname === '/api/live') return 'live';
    if (pathname === '/api/remote-workers' || pathname === '/api/remote-workers/registry') return 'workers';
    if (pathname === '/api/tournaments' || /^\/api\/tournaments\/[1-9][0-9]{0,17}\/view$/.test(pathname)) {
      return 'tournaments';
    }
    return null;
  }

  function installFetchObserver(targetWindow, targetMonitor) {
    if (!targetWindow || typeof targetWindow.fetch !== 'function' || !targetMonitor) {
      return () => {};
    }
    if (targetWindow.fetch.__arenaPanelAlertsWrapped) {
      return () => {};
    }
    const originalFetch = targetWindow.fetch;
    const baseOrigin = (targetWindow.location && targetWindow.location.origin && targetWindow.location.origin !== 'null')
      ? targetWindow.location.origin
      : 'http://localhost';

    function wrappedFetch(input, init) {
      const promise = originalFetch.apply(this, arguments);
      const route = classifyWatchedRequest(input, init, baseOrigin);
      if (route && promise && typeof promise.then === 'function') {
        promise.then(response => {
          if (!response || !response.ok || typeof response.clone !== 'function') return;
          const cloned = response.clone();
          if (!cloned || typeof cloned.json !== 'function') return;
          cloned.json().then(data => {
            try {
              if (route === 'live') targetMonitor.ingestLive(data);
              else if (route === 'workers') targetMonitor.ingestWorkers(data);
              else if (route === 'tournaments') targetMonitor.ingestTournaments(data);
            } catch (_err) {
              // Passive observer must never affect caller behavior.
            }
          }).catch(() => {});
        }).catch(() => {});
      }
      return promise;
    }
    wrappedFetch.__arenaPanelAlertsWrapped = true;
    targetWindow.fetch = wrappedFetch;

    return () => {
      if (targetWindow.fetch === wrappedFetch) {
        targetWindow.fetch = originalFetch;
      }
    };
  }

  function formatAlertTime(timestamp) {
    try {
      return new Date(timestamp).toLocaleTimeString('pl-PL', {
        hour: '2-digit',
        minute: '2-digit',
        second: '2-digit'
      });
    } catch (_err) {
      return '';
    }
  }

  function severityLabel(severity) {
    if (severity === 'error') return 'Błąd';
    if (severity === 'warning') return 'Ostrzeżenie';
    if (severity === 'success') return 'Turniej';
    return 'Info';
  }

  function createPanelController(doc, win, options = {}) {
    let initialMuted = Boolean(options.muted);
    try {
      if (win && win.localStorage) {
        const stored = win.localStorage.getItem(STORAGE_KEY_MUTED);
        if (stored === '1' || stored === 'true') initialMuted = true;
      }
    } catch (_err) {
      // Storage may be unavailable in private browsing or tests.
    }

    let expanded = false;
    let userCollapsed = false;
    let monitor = null;

    function getElements() {
      if (!doc || typeof doc.getElementById !== 'function') return null;
      const root = doc.getElementById('panel-alerts');
      if (!root) return null;
      return {
        root,
        count: doc.getElementById('panel-alerts-count'),
        status: doc.getElementById('panel-alerts-status'),
        toggle: doc.getElementById('panel-alerts-toggle'),
        mute: doc.getElementById('panel-alerts-mute'),
        clear: doc.getElementById('panel-alerts-clear'),
        list: doc.getElementById('panel-alerts-list')
      };
    }

    function render(changeReason) {
      const els = getElements();
      if (!els || !monitor) return;
      const currentAlerts = monitor.getAlerts();
      const count = currentAlerts.length;
      const muted = monitor.isMuted();

      if (count > 0 && !userCollapsed && (
        changeReason === 'worker_disconnect' ||
        changeReason === 'error_streak' ||
        changeReason === 'tournament_completed'
      )) {
        expanded = true;
      }
      if (count === 0) {
        expanded = false;
        userCollapsed = false;
      }

      els.root.setAttribute('data-alerts-count', String(count));
      els.root.setAttribute('data-alerts-muted', muted ? 'true' : 'false');

      if (els.count) {
        els.count.textContent = String(count);
        els.count.setAttribute('title', 'Liczba aktywnych alertów: ' + String(count));
      }

      if (els.status) {
        let statusText = 'Brak aktywnych alertów operacyjnych.';
        if (muted && count === 0) {
          statusText = 'Alerty operacyjne są wyciszone.';
        } else if (muted && count > 0) {
          statusText = 'Alerty wyciszone · aktywne: ' + String(count) + '.';
        } else if (count > 0) {
          const latest = currentAlerts[0];
          statusText = latest.title + (latest.detail ? ' — ' + latest.detail : '');
        }
        if (els.status.textContent !== statusText) {
          els.status.textContent = statusText;
        }
      }

      if (els.mute) {
        els.mute.setAttribute('aria-pressed', muted ? 'true' : 'false');
        els.mute.textContent = muted ? 'Włącz alerty' : 'Wycisz alerty';
      }

      if (els.clear) {
        els.clear.disabled = count === 0;
      }

      if (els.toggle) {
        els.toggle.setAttribute('aria-expanded', expanded ? 'true' : 'false');
        els.toggle.textContent = expanded ? 'Ukryj' : 'Szczegóły';
      }

      if (els.list) {
        els.list.hidden = !expanded || count === 0;
        const nodes = currentAlerts.map(alert => {
          const item = doc.createElement('li');
          item.className = 'panel-alerts__item panel-alerts__item--' + alert.severity;
          item.setAttribute('data-alert-id', alert.id);
          item.setAttribute('data-alert-type', alert.type);

          const body = doc.createElement('div');
          body.className = 'panel-alerts__item-body';

          const metaRow = doc.createElement('div');
          metaRow.className = 'panel-alerts__item-meta';

          const badge = doc.createElement('span');
          badge.className = 'panel-alerts__severity panel-alerts__severity--' + alert.severity;
          badge.textContent = severityLabel(alert.severity);
          metaRow.appendChild(badge);

          const title = doc.createElement('strong');
          title.className = 'panel-alerts__item-title';
          title.textContent = alert.title;
          metaRow.appendChild(title);

          const timeText = formatAlertTime(alert.timestamp);
          if (timeText) {
            const timeEl = doc.createElement('time');
            timeEl.className = 'panel-alerts__item-time';
            timeEl.textContent = timeText;
            metaRow.appendChild(timeEl);
          }

          body.appendChild(metaRow);

          if (alert.detail) {
            const detail = doc.createElement('p');
            detail.className = 'panel-alerts__item-detail';
            detail.textContent = alert.detail;
            body.appendChild(detail);
          }

          const dismissBtn = doc.createElement('button');
          dismissBtn.type = 'button';
          dismissBtn.className = 'secondary panel-alerts__dismiss';
          dismissBtn.setAttribute('data-alert-dismiss', alert.id);
          dismissBtn.setAttribute('data-icon', 'x');
          dismissBtn.setAttribute('aria-label', 'Zamknij alert: ' + alert.title);
          dismissBtn.textContent = 'Zamknij';

          item.appendChild(body);
          item.appendChild(dismissBtn);
          return item;
        });
        if (typeof els.list.replaceChildren === 'function') {
          els.list.replaceChildren(...nodes);
        } else {
          els.list.textContent = '';
          for (const node of nodes) els.list.appendChild(node);
        }
      }
    }

    monitor = createAlertMonitor({
      ...options,
      muted: initialMuted,
      onAlert: alert => { if (win && win.ArenaPanelNotify) void win.ArenaPanelNotify.alert(alert); },
      onChange: event => {
        if (event.reason === 'mute') {
          try {
            if (win && win.localStorage) {
              win.localStorage.setItem(STORAGE_KEY_MUTED, event.muted ? '1' : '0');
            }
          } catch (_err) {
            // Ignore storage errors.
          }
        }
        render(event.reason);
      }
    });

    function handleClick(event) {
      const target = event && event.target;
      if (!target) return;

      const matchId = id => (target.closest ? target.closest('#' + id) : (target.id === id ? target : null));
      if (matchId('panel-alerts-mute')) {
        event.preventDefault && event.preventDefault();
        monitor.toggleMute();
        return;
      }
      if (matchId('panel-alerts-clear')) {
        event.preventDefault && event.preventDefault();
        monitor.clear();
        return;
      }
      if (matchId('panel-alerts-toggle')) {
        event.preventDefault && event.preventDefault();
        if (monitor.getCount() > 0) {
          expanded = !expanded;
          userCollapsed = !expanded;
        } else {
          expanded = false;
        }
        render('toggle');
        return;
      }

      const dismissNode = target.closest
        ? target.closest('[data-alert-dismiss]')
        : (typeof target.getAttribute === 'function' && target.getAttribute('data-alert-dismiss') ? target : null);
      if (dismissNode) {
        event.preventDefault && event.preventDefault();
        const alertId = dismissNode.getAttribute('data-alert-dismiss');
        if (alertId) {
          monitor.dismiss(alertId);
          const els = getElements();
          if (els && monitor.getCount() === 0 && els.toggle && typeof els.toggle.focus === 'function') {
            els.toggle.focus();
          }
        }
      }
    }

    if (doc && typeof doc.addEventListener === 'function') {
      doc.addEventListener('click', handleClick);
    }

    const uninstallFetch = installFetchObserver(win, monitor);

    // arena.js reads the Workers only in the visible live view. With notifications on (#915),
    // a hidden tab must still notice a lost Worker; the observer above ingests the answer.
    if (win && typeof win.setInterval === 'function') {
      win.setInterval(() => {
        const notify = win.ArenaPanelNotify;
        if (!doc.hidden || monitor.isMuted() || !notify || !notify.isEnabled()) return;
        win.fetch('/api/remote-workers/registry', { credentials: 'same-origin', cache: 'no-store' }).catch(() => {});
      }, BACKGROUND_WORKERS_MS);
    }
    render('init');

    return Object.freeze({
      monitor,
      render,
      uninstallFetch,
      getAlerts: () => monitor.getAlerts(),
      getCount: () => monitor.getCount(),
      isMuted: () => monitor.isMuted(),
      setMuted: next => monitor.setMuted(next),
      toggleMute: () => monitor.toggleMute(),
      dismissAlert: id => monitor.dismiss(id),
      clearAlerts: () => monitor.clear(),
      ingestWorkers: (payload, now) => monitor.ingestWorkers(payload, now),
      ingestLive: (payload, now) => monitor.ingestLive(payload, now),
      ingestTournaments: (payload, now) => monitor.ingestTournaments(payload, now),
      reset: () => {
        expanded = false;
        userCollapsed = false;
        monitor.reset();
      }
    });
  }

  const exportsObject = {
    STORAGE_KEY_MUTED,
    DEFAULT_ERROR_STREAK_THRESHOLD,
    ACTIVE_WORKER_STATES,
    OFFLINE_WORKER_STATES,
    OBSERVED_TOURNAMENT_STATES,
    COMPLETED_TOURNAMENT_STATES,
    normalizeWorkerState,
    isErrorStreakEvent,
    classifyLiveEvent,
    classifyWatchedRequest,
    createAlertMonitor,
    installFetchObserver,
    createPanelController
  };

  if (typeof window !== 'undefined' && typeof document !== 'undefined') {
    const controller = createPanelController(document, window);
    window.ArenaPanelAlerts = Object.freeze({
      ...exportsObject,
      monitor: controller.monitor,
      getAlerts: controller.getAlerts,
      getCount: controller.getCount,
      isMuted: controller.isMuted,
      setMuted: controller.setMuted,
      toggleMute: controller.toggleMute,
      dismissAlert: controller.dismissAlert,
      clearAlerts: controller.clearAlerts,
      ingestWorkers: controller.ingestWorkers,
      ingestLive: controller.ingestLive,
      ingestTournaments: controller.ingestTournaments,
      reset: controller.reset,
      render: controller.render
    });
  }

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = exportsObject;
  }
})();
