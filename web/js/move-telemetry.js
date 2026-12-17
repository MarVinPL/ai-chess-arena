/* Issue #658: Per-move telemetry inspector in live and replay views. */
(() => {
  'use strict';

  const FALLBACK_DASH = '—';
  const FALLBACK_NONE = 'brak';
  const LIVE_SCOPE = 'live';
  const LIVE_INSPECTOR_ID = 'move-telemetry-live-inspector';
  const PGN_MOVE_NUM_RE = /^\d+\.(\.\.)?$/;
  const PGN_RESULT_TOKENS = new Set(['1-0', '0-1', '1/2-1/2', '*']);

  const scopes = new Map();
  let activeScopeId = null;
  let lastLivePayload = null;
  let lastStatePayload = null;
  let syncTimer = null;
  let hooksInstalled = false;
  let fetchWrapped = false;
  let suppressClickTarget = null;

  function isFiniteNonNeg(value) {
    return typeof value === 'number' && Number.isFinite(value) && value >= 0;
  }

  function isPositiveFinite(value) {
    return typeof value === 'number' && Number.isFinite(value) && value > 0;
  }

  function isNonNegInt(value) {
    return typeof value === 'number' && Number.isInteger(value) && value >= 0;
  }

  function cleanText(value) {
    if (typeof value !== 'string') return null;
    const trimmed = value.trim();
    return trimmed ? trimmed : null;
  }

  function normalizeColor(value) {
    const raw = cleanText(value);
    if (!raw) return null;
    const lower = raw.toLowerCase();
    if (lower === 'white' || lower === 'w' || lower === 'białe') return 'white';
    if (lower === 'black' || lower === 'b' || lower === 'czarne') return 'black';
    return null;
  }

  function parsePgnMoves(pgnText) {
    if (typeof pgnText !== 'string' || !pgnText.trim()) return [];
    const lines = pgnText.replace(/\r\n?/g, '\n').split('\n');
    const bodyLines = [];
    let inHeaders = true;
    for (const line of lines) {
      const stripped = line.trim();
      if (inHeaders) {
        if (/^\[[A-Za-z0-9_]+\s+"[^"]*"\]$/.test(stripped)) continue;
        if (!stripped) continue;
        inHeaders = false;
      }
      bodyLines.push(line);
    }
    let body = bodyLines.join(' ');
    // Strip brace comments, semicolon comments, and simple parenthesized variations.
    body = body.replace(/\{[^}]*\}/g, ' ').replace(/;[^\n]*/g, ' ');
    let prev = '';
    while (body !== prev) {
      prev = body;
      body = body.replace(/\([^()]*\)/g, ' ');
    }
    const tokens = body.trim().split(/\s+/).filter(Boolean);
    const moves = [];
    for (const token of tokens) {
      if (PGN_MOVE_NUM_RE.test(token) || PGN_RESULT_TOKENS.has(token)) continue;
      if (token.startsWith('$')) continue;
      const cleaned = token.replace(/^\d+\.+/, '').trim();
      if (cleaned) moves.push(cleaned);
    }
    return moves;
  }

  function deriveAttempts(raw) {
    if (Array.isArray(raw.budget_observations) && raw.budget_observations.length) {
      const validObs = raw.budget_observations.filter(obs => obs && typeof obs === 'object');
      if (validObs.length) {
        const illegal = validObs.filter(obs => obs.valid_move === false).length;
        return { illegalAttempts: illegal, totalAttempts: validObs.length };
      }
    }
    for (const key of ['illegal_attempts', 'illegalAttempts', 'retries', 'invalid_attempts']) {
      if (isNonNegInt(raw[key])) {
        const illegal = raw[key];
        const explicitTotal = isNonNegInt(raw.total_attempts) && raw.total_attempts >= 1
          ? raw.total_attempts
          : (isNonNegInt(raw.totalAttempts) && raw.totalAttempts >= 1 ? raw.totalAttempts : 1 + illegal);
        return { illegalAttempts: illegal, totalAttempts: explicitTotal };
      }
    }
    return { illegalAttempts: null, totalAttempts: null };
  }

  function deriveTokensPerSecond(raw, seconds) {
    for (const key of ['tokens_per_second', 'tokensPerSecond', 'effective_tokens_per_second', 'tok_s', 'tok_per_sec']) {
      if (isPositiveFinite(raw[key])) return raw[key];
    }
    if (!isPositiveFinite(seconds) || raw.arbiter_intervention) return null;
    if (Array.isArray(raw.budget_observations) && raw.budget_observations.length) {
      let totalTokens = 0;
      let valid = true;
      for (let i = 0; i < raw.budget_observations.length; i += 1) {
        const obs = raw.budget_observations[i];
        if (!obs || typeof obs !== 'object') { valid = false; break; }
        if (obs.attempt != null && obs.attempt !== i + 1) { valid = false; break; }
        if (!isNonNegInt(obs.completion_tokens)) { valid = false; break; }
        totalTokens += obs.completion_tokens;
      }
      const last = raw.budget_observations[raw.budget_observations.length - 1];
      if (valid && last && last.valid_move === true && totalTokens > 0) {
        return totalTokens / seconds;
      }
    }
    for (const key of ['completion_tokens', 'tokens']) {
      if (isNonNegInt(raw[key]) && raw[key] > 0) {
        return raw[key] / seconds;
      }
    }
    return null;
  }

  function deriveFallbackReason(raw) {
    const direct = cleanText(raw.fallback_reason)
      || cleanText(raw.fallbackReason)
      || cleanText(raw.move_override_reason)
      || cleanText(raw.moveOverrideReason);
    if (direct) return direct;
    if (typeof raw.move_override === 'string' && raw.move_override.trim()) {
      return raw.move_override.trim();
    }
    if (raw.move_override === true) return 'move_override';
    if (raw.arbiter_intervention === true) {
      const sig = raw.arbiter_signal;
      if (sig && typeof sig === 'object') {
        const parts = [cleanText(sig.type), cleanText(sig.reason)].filter(Boolean);
        if (parts.length) return 'arbiter: ' + parts.join(' — ');
      }
      return 'interwencja sędziego';
    }
    return null;
  }

  function extractMoveTelemetry(rawMove, index = 0, context = {}) {
    const raw = rawMove && typeof rawMove === 'object' ? rawMove : {};
    const ctx = context && typeof context === 'object' ? context : {};

    let ply = index + 1;
    if (isNonNegInt(raw.ply) && raw.ply >= 1) ply = raw.ply;
    else if (isNonNegInt(raw.move_number) && raw.move_number >= 1) ply = raw.move_number;

    const san = cleanText(raw.san) || cleanText(ctx.fallbackSan) || null;
    const uci = cleanText(raw.uci) || null;
    const color = normalizeColor(raw.color)
      || normalizeColor(raw.by)
      || normalizeColor(ctx.color)
      || null;

    let model = cleanText(raw.model) || cleanText(raw.model_name) || null;
    if (!model) {
      if (color === 'white' && cleanText(ctx.whiteModel)) model = cleanText(ctx.whiteModel);
      else if (color === 'black' && cleanText(ctx.blackModel)) model = cleanText(ctx.blackModel);
      else if (cleanText(ctx.activeModel)) model = cleanText(ctx.activeModel);
    }

    const worker = cleanText(raw.worker_id)
      || cleanText(raw.worker_name)
      || cleanText(raw.worker)
      || cleanText(ctx.workerId)
      || null;

    let seconds = null;
    for (const key of ['seconds', 'elapsed_seconds', 'move_seconds', 'duration_seconds']) {
      if (isFiniteNonNeg(raw[key])) { seconds = raw[key]; break; }
    }
    if (seconds === null && isFiniteNonNeg(ctx.fallbackSeconds)) {
      seconds = ctx.fallbackSeconds;
    }

    let responseMs = null;
    for (const key of ['response_ms', 'responseMs', 'elapsed_ms', 'latency_ms', 'duration_ms']) {
      if (isFiniteNonNeg(raw[key])) { responseMs = Math.round(raw[key]); break; }
    }
    if (responseMs === null && seconds !== null) {
      responseMs = Math.round(seconds * 1000);
    }
    if (seconds === null && responseMs !== null) {
      seconds = responseMs / 1000;
    }

    const { illegalAttempts, totalAttempts } = deriveAttempts(raw);
    const tokensPerSecond = deriveTokensPerSecond(raw, seconds);
    const fallbackReason = deriveFallbackReason(raw);

    return {
      ply,
      san,
      uci,
      color,
      model,
      worker,
      seconds,
      responseMs,
      illegalAttempts,
      totalAttempts,
      tokensPerSecond,
      fallbackReason,
      arbiterIntervention: Boolean(raw.arbiter_intervention),
      modelProposedUci: cleanText(raw.model_proposed_uci) || null,
    };
  }

  function extractGameMoves(gameData) {
    const data = gameData && typeof gameData === 'object' ? gameData : {};
    const whiteModel = cleanText(data.white_model) || cleanText(data.white) || null;
    const blackModel = cleanText(data.black_model) || cleanText(data.black) || null;
    const pgnSans = parsePgnMoves(data.pgn || data.pgn_with_metadata || '');

    let moveTimes = [];
    if (Array.isArray(data.move_times)) {
      moveTimes = data.move_times;
    } else if (typeof data.move_times_json === 'string' && data.move_times_json.trim()) {
      try {
        const parsedTimes = JSON.parse(data.move_times_json);
        if (Array.isArray(parsedTimes)) moveTimes = parsedTimes;
      } catch (_err) {
        moveTimes = [];
      }
    }

    let rawMoves = null;
    if (Array.isArray(data.move_telemetry) && data.move_telemetry.length) {
      rawMoves = data.move_telemetry;
    } else if (Array.isArray(data.moves) && data.moves.length) {
      rawMoves = data.moves;
    } else if (typeof data.inference_metadata_json === 'string' && data.inference_metadata_json.trim()) {
      try {
        const parsed = JSON.parse(data.inference_metadata_json);
        if (Array.isArray(parsed) && parsed.length) rawMoves = parsed;
      } catch (_err) {
        rawMoves = null;
      }
    }

    const result = [];
    const seenPlies = new Set();

    if (Array.isArray(rawMoves) && rawMoves.length) {
      for (let i = 0; i < rawMoves.length; i += 1) {
        const item = rawMoves[i];
        if (!item || typeof item !== 'object') continue;
        const ply = isNonNegInt(item.ply) && item.ply >= 1 ? item.ply : (i + 1);
        const pgnIdx = ply - 1;
        const inferredColor = ply % 2 === 1 ? 'white' : 'black';
        const record = extractMoveTelemetry(item, i, {
          fallbackSan: pgnIdx >= 0 && pgnIdx < pgnSans.length ? pgnSans[pgnIdx] : null,
          fallbackSeconds: pgnIdx >= 0 && pgnIdx < moveTimes.length ? moveTimes[pgnIdx] : null,
          color: inferredColor,
          whiteModel,
          blackModel,
        });
        result.push(record);
        seenPlies.add(record.ply);
      }
      // Supplement trailing PGN plies missing from partial metadata records.
      for (let i = 0; i < pgnSans.length; i += 1) {
        const ply = i + 1;
        if (seenPlies.has(ply)) continue;
        result.push(extractMoveTelemetry({ ply, san: pgnSans[i] }, i, {
          fallbackSeconds: i < moveTimes.length ? moveTimes[i] : null,
          color: ply % 2 === 1 ? 'white' : 'black',
          whiteModel,
          blackModel,
        }));
      }
      result.sort((a, b) => a.ply - b.ply);
      return result;
    }

    const count = Math.max(pgnSans.length, moveTimes.length);
    for (let i = 0; i < count; i += 1) {
      const ply = i + 1;
      result.push(extractMoveTelemetry({ ply, san: pgnSans[i] || null }, i, {
        fallbackSeconds: i < moveTimes.length ? moveTimes[i] : null,
        color: ply % 2 === 1 ? 'white' : 'black',
        whiteModel,
        blackModel,
      }));
    }
    return result;
  }

  function formatMovePrefix(record) {
    const ply = record && isNonNegInt(record.ply) && record.ply >= 1 ? record.ply : 1;
    const fullMove = Math.ceil(ply / 2);
    const isBlack = record && record.color ? record.color === 'black' : (ply % 2 === 0);
    return isBlack ? `${fullMove}…` : `${fullMove}.`;
  }

  function formatTelemetryView(record) {
    const rec = record && typeof record === 'object' ? record : extractMoveTelemetry({}, 0);
    const prefix = formatMovePrefix(rec);
    const plyLabel = `#${rec.ply} (${prefix})`;

    let sanUci = FALLBACK_DASH;
    if (rec.san && rec.uci) sanUci = `${rec.san} (${rec.uci})`;
    else if (rec.san) sanUci = rec.san;
    else if (rec.uci) sanUci = rec.uci;

    const colorLabel = rec.color === 'white' ? 'Białe' : (rec.color === 'black' ? 'Czarne' : FALLBACK_DASH);
    const modelLabel = rec.model || FALLBACK_DASH;
    const workerLabel = rec.worker || FALLBACK_DASH;
    const responseMsLabel = isFiniteNonNeg(rec.responseMs) ? `${Math.round(rec.responseMs)} ms` : FALLBACK_DASH;

    let retriesLabel = FALLBACK_DASH;
    if (isNonNegInt(rec.illegalAttempts)) {
      if (rec.illegalAttempts > 0 && isNonNegInt(rec.totalAttempts) && rec.totalAttempts > 1) {
        retriesLabel = `${rec.illegalAttempts} (próby: ${rec.totalAttempts})`;
      } else {
        retriesLabel = String(rec.illegalAttempts);
      }
    }

    const tokensPerSecondLabel = isPositiveFinite(rec.tokensPerSecond)
      ? `${rec.tokensPerSecond.toFixed(1)} tok/s`
      : FALLBACK_DASH;

    const fallbackLabel = rec.fallbackReason || FALLBACK_NONE;

    const moveShort = rec.san || rec.uci || FALLBACK_DASH;
    const summaryParts = [`${prefix} ${moveShort}`];
    if (rec.san && rec.uci) summaryParts[0] = `${prefix} ${rec.san} (${rec.uci})`;
    if (responseMsLabel !== FALLBACK_DASH) summaryParts.push(responseMsLabel);

    return {
      plyLabel,
      prefix,
      moveShort,
      sanUci,
      colorLabel,
      modelLabel,
      workerLabel,
      responseMsLabel,
      retriesLabel,
      tokensPerSecondLabel,
      fallbackLabel,
      summaryLine: summaryParts.join(' · '),
    };
  }

  function createEl(tag, className, text) {
    const el = document.createElement(tag);
    if (className) el.className = className;
    if (text !== undefined && text !== null) el.textContent = String(text);
    return el;
  }

  function clearChildren(node) {
    if (!node) return;
    if (typeof node.replaceChildren === 'function') {
      node.replaceChildren();
    } else {
      node.textContent = '';
    }
  }

  function buildInspectorContents(inspectorEl, record, scopeId) {
    const view = formatTelemetryView(record);
    clearChildren(inspectorEl);

    const header = createEl('div', 'move-telemetry-inspector__header');
    const title = createEl('strong', 'move-telemetry-inspector__title', `Telemetria ruchu ${view.plyLabel} · ${view.sanUci}`);
    const closeBtn = createEl('button', 'secondary move-telemetry-close', 'Zamknij');
    closeBtn.type = 'button';
    closeBtn.setAttribute('data-telemetry-close', scopeId);
    closeBtn.setAttribute('aria-label', 'Zamknij inspektor telemetrii ruchu (Esc)');
    header.appendChild(title);
    header.appendChild(closeBtn);

    const dl = createEl('dl', 'move-telemetry-grid');
    const rows = [
      ['Numer ruchu', view.plyLabel, 'ply'],
      ['SAN / UCI', view.sanUci, 'move'],
      ['Strona', view.colorLabel, 'color'],
      ['Model', view.modelLabel, 'model'],
      ['Worker', view.workerLabel, 'worker'],
      ['Czas odpowiedzi', view.responseMsLabel, 'response-ms'],
      ['Nielegalne próby / retry', view.retriesLabel, 'retries'],
      ['Prędkość (tok/s)', view.tokensPerSecondLabel, 'tok-s'],
      ['Powód fallbacku', view.fallbackLabel, 'fallback'],
    ];
    for (const [label, value, fieldKey] of rows) {
      const item = createEl('div', 'move-telemetry-field');
      item.setAttribute('data-telemetry-field', fieldKey);
      if (fieldKey === 'fallback' && record.fallbackReason) {
        item.classList?.add('move-telemetry-field--warn');
      }
      if (fieldKey === 'retries' && isNonNegInt(record.illegalAttempts) && record.illegalAttempts > 0) {
        item.classList?.add('move-telemetry-field--warn');
      }
      const dt = createEl('dt', null, label);
      const dd = createEl('dd', null, value);
      item.appendChild(dt);
      item.appendChild(dd);
      dl.appendChild(item);
    }

    inspectorEl.appendChild(header);
    inspectorEl.appendChild(dl);
    inspectorEl.hidden = false;
    inspectorEl.setAttribute('data-telemetry-open', 'true');
    inspectorEl.setAttribute('data-telemetry-ply', String(record.ply));
  }

  function updateButtonSelection(scope) {
    if (!scope || !scope.listEl || typeof scope.listEl.querySelectorAll !== 'function') return;
    const buttons = scope.listEl.querySelectorAll('[data-telemetry-move]');
    for (const btn of buttons) {
      const idx = Number(btn.getAttribute('data-telemetry-move'));
      const selected = scope.selectedIndex !== null && idx === scope.selectedIndex;
      btn.setAttribute('aria-pressed', selected ? 'true' : 'false');
      if (btn.classList) {
        if (selected) btn.classList.add('is-selected');
        else btn.classList.remove('is-selected');
      }
    }
  }

  function selectMove(scopeId, index, options = {}) {
    const scope = scopes.get(scopeId);
    if (!scope || !scope.inspectorEl) return null;
    if (!Number.isInteger(index) || index < 0 || index >= scope.moves.length) return null;

    if (options.toggle && scope.selectedIndex === index && !scope.inspectorEl.hidden) {
      closeInspector(scopeId, { restoreFocus: false });
      return null;
    }

    const record = scope.moves[index];
    scope.selectedIndex = index;
    if (options.triggerEl) {
      scope.triggerEl = options.triggerEl;
    } else if (scope.listEl && typeof scope.listEl.querySelector === 'function') {
      scope.triggerEl = scope.listEl.querySelector(`[data-telemetry-move="${index}"]`);
    }
    buildInspectorContents(scope.inspectorEl, record, scopeId);
    updateButtonSelection(scope);
    activeScopeId = scopeId;
    return record;
  }

  function closeInspector(scopeId, options = {}) {
    const targetId = scopeId || activeScopeId;
    if (!targetId) return false;
    const scope = scopes.get(targetId);
    if (!scope || !scope.inspectorEl) return false;

    const wasOpen = !scope.inspectorEl.hidden;
    const trigger = scope.triggerEl;
    scope.selectedIndex = null;
    scope.inspectorEl.hidden = true;
    scope.inspectorEl.setAttribute('data-telemetry-open', 'false');
    scope.inspectorEl.removeAttribute?.('data-telemetry-ply');
    clearChildren(scope.inspectorEl);
    updateButtonSelection(scope);
    if (activeScopeId === targetId) activeScopeId = null;

    if (wasOpen && options.restoreFocus && trigger && typeof trigger.focus === 'function') {
      trigger.focus();
    }
    return wasOpen;
  }

  function makeMoveButton(record, index, scopeId, mode) {
    const view = formatTelemetryView(record);
    const btn = createEl('button', `move-telemetry-item move-telemetry-item--${mode}`);
    btn.type = 'button';
    btn.setAttribute('data-telemetry-scope', scopeId);
    btn.setAttribute('data-telemetry-move', String(index));
    btn.setAttribute('aria-pressed', 'false');
    btn.setAttribute('aria-label', `Ruch ${view.plyLabel}: ${view.sanUci}, czas ${view.responseMsLabel}`);

    const labelSpan = createEl('span', 'move-telemetry-item__label', mode === 'replay' ? `${view.prefix} ${view.moveShort}` : view.summaryLine);
    btn.appendChild(labelSpan);

    const badges = [];
    if (mode === 'replay' && view.responseMsLabel !== FALLBACK_DASH) {
      badges.push({ text: view.responseMsLabel, kind: 'time' });
    }
    if (isNonNegInt(record.illegalAttempts) && record.illegalAttempts > 0) {
      badges.push({ text: `retry:${record.illegalAttempts}`, kind: 'retry' });
    }
    if (record.fallbackReason) {
      badges.push({ text: 'fallback', kind: 'fallback' });
    }
    if (badges.length) {
      const metaSpan = createEl('span', 'move-telemetry-item__badges');
      for (const b of badges) {
        metaSpan.appendChild(createEl('span', `move-telemetry-badge move-telemetry-badge--${b.kind}`, b.text));
      }
      btn.appendChild(metaSpan);
    }
    return btn;
  }

  function ensureLiveInspector(host) {
    let inspector = document.getElementById(LIVE_INSPECTOR_ID);
    if (!inspector) {
      inspector = createEl('section', 'move-telemetry-inspector move-telemetry-inspector--live');
      inspector.id = LIVE_INSPECTOR_ID;
      inspector.setAttribute('role', 'region');
      inspector.setAttribute('aria-label', 'Inspektor telemetrii wybranego ruchu na żywo');
      inspector.setAttribute('aria-live', 'polite');
      inspector.hidden = true;
      inspector.setAttribute('data-telemetry-open', 'false');
      if (host && host.parentNode && typeof host.parentNode.insertBefore === 'function') {
        host.parentNode.insertBefore(inspector, host.nextSibling || null);
      } else if (document.body && typeof document.body.appendChild === 'function') {
        document.body.appendChild(inspector);
      }
    }
    return inspector;
  }

  function movesFingerprint(moves) {
    return moves.map(m => `${m.ply}:${m.san || ''}:${m.uci || ''}:${m.responseMs ?? ''}:${m.illegalAttempts ?? ''}:${m.tokensPerSecond ?? ''}:${m.fallbackReason || ''}:${m.model || ''}:${m.worker || ''}`).join('|');
  }

  function renderLiveMoves(host, rawMoves, context = {}) {
    if (!host) return [];
    const list = Array.isArray(rawMoves) ? rawMoves : [];
    const moves = list.map((m, idx) => extractMoveTelemetry(m, idx, context));
    const inspectorEl = ensureLiveInspector(host);
    const existing = scopes.get(LIVE_SCOPE);
    const fp = movesFingerprint(moves);

    // Avoid rebuilding identical live move buttons so keyboard focus stays intact during polling.
    const hasRenderedButtons = Boolean(
      host.querySelector && host.querySelector(`[data-telemetry-scope="${LIVE_SCOPE}"]`)
    );
    if (existing && existing.fingerprint === fp && (moves.length === 0 || hasRenderedButtons)) {
      return moves;
    }

    const prevSelected = existing ? existing.selectedIndex : null;
    clearChildren(host);

    if (!moves.length) {
      host.textContent = 'Brak ruchów.';
      scopes.set(LIVE_SCOPE, {
        moves: [],
        listEl: host,
        inspectorEl,
        selectedIndex: null,
        triggerEl: null,
        fingerprint: fp,
        mode: 'live',
      });
      closeInspector(LIVE_SCOPE, { restoreFocus: false });
      return moves;
    }

    const listWrap = createEl('div', 'move-telemetry-list move-telemetry-list--live');
    listWrap.setAttribute('role', 'list');
    listWrap.setAttribute('aria-label', 'Lista ruchów z telemetrią');
    for (let i = 0; i < moves.length; i += 1) {
      const btn = makeMoveButton(moves[i], i, LIVE_SCOPE, 'live');
      listWrap.appendChild(btn);
    }
    host.appendChild(listWrap);

    scopes.set(LIVE_SCOPE, {
      moves,
      listEl: listWrap,
      inspectorEl,
      selectedIndex: null,
      triggerEl: null,
      fingerprint: fp,
      mode: 'live',
    });

    if (prevSelected !== null && prevSelected < moves.length) {
      selectMove(LIVE_SCOPE, prevSelected, { toggle: false });
    } else if (prevSelected !== null) {
      closeInspector(LIVE_SCOPE, { restoreFocus: false });
    }
    return moves;
  }

  function renderReplaySection(host, gameData) {
    if (!host) return [];
    const moves = extractGameMoves(gameData);
    const scopeId = 'replay-' + (host.id || 'preview');

    // Remove any previous replay telemetry container in this host.
    const oldSection = host.querySelector ? host.querySelector('.move-telemetry-replay') : null;
    if (oldSection && oldSection.parentNode && typeof oldSection.parentNode.removeChild === 'function') {
      oldSection.parentNode.removeChild(oldSection);
    }

    const section = createEl('section', 'move-telemetry-replay');
    section.setAttribute('aria-label', 'Inspektor telemetrii ruchów w powtórce');

    const titleRow = createEl('div', 'move-telemetry-replay__header');
    const heading = createEl('strong', 'move-telemetry-replay__title', 'Telemetria ruchów');
    const hint = createEl('span', 'move-telemetry-replay__hint', 'Kliknij ruch lub użyj Enter/Spacji, aby sprawdzić telemetrię (Esc zamyka).');
    titleRow.appendChild(heading);
    titleRow.appendChild(hint);
    section.appendChild(titleRow);

    const inspectorEl = createEl('section', 'move-telemetry-inspector move-telemetry-inspector--replay');
    inspectorEl.setAttribute('role', 'region');
    inspectorEl.setAttribute('aria-label', 'Szczegóły telemetrii ruchu z powtórki');
    inspectorEl.setAttribute('aria-live', 'polite');
    inspectorEl.hidden = true;
    inspectorEl.setAttribute('data-telemetry-open', 'false');

    if (!moves.length) {
      section.appendChild(createEl('p', 'move-telemetry-empty', 'Brak zapisanych ruchów do inspekcji telemetrii.'));
      scopes.set(scopeId, {
        moves: [],
        listEl: section,
        inspectorEl,
        selectedIndex: null,
        triggerEl: null,
        fingerprint: '',
        mode: 'replay',
      });
    } else {
      const listWrap = createEl('div', 'move-telemetry-list move-telemetry-list--replay');
      listWrap.setAttribute('role', 'list');
      listWrap.setAttribute('aria-label', 'Lista ruchów partii');
      for (let i = 0; i < moves.length; i += 1) {
        listWrap.appendChild(makeMoveButton(moves[i], i, scopeId, 'replay'));
      }
      section.appendChild(listWrap);
      section.appendChild(inspectorEl);
      scopes.set(scopeId, {
        moves,
        listEl: listWrap,
        inspectorEl,
        selectedIndex: null,
        triggerEl: null,
        fingerprint: movesFingerprint(moves),
        mode: 'replay',
      });
    }

    const pgnPre = host.querySelector ? host.querySelector('.game-export-pgn') : null;
    if (pgnPre && pgnPre.parentNode === host && typeof host.insertBefore === 'function') {
      host.insertBefore(section, pgnPre);
    } else if (typeof host.appendChild === 'function') {
      host.appendChild(section);
    }
    return moves;
  }

  function syncLiveViewMoves() {
    syncTimer = null;
    const movesEl = document.getElementById('moves');
    if (!movesEl) return;

    const live = lastLivePayload;
    const liveMoves = live && Array.isArray(live.move_telemetry) && live.move_telemetry.length
      ? live.move_telemetry
      : (live && Array.isArray(live.moves) ? live.moves : []);

    if (live && (live.pairing_id || liveMoves.length > 0)) {
      renderLiveMoves(movesEl, liveMoves, {
        whiteModel: live.white,
        blackModel: live.black,
        workerId: live.worker_id,
      });
      return;
    }

    if (lastStatePayload && Array.isArray(lastStatePayload.moves)) {
      renderLiveMoves(movesEl, lastStatePayload.moves, {
        activeModel: lastStatePayload.active_model,
      });
    }
  }

  function scheduleLiveSync() {
    if (syncTimer !== null) return;
    if (typeof setTimeout === 'function') {
      syncTimer = setTimeout(syncLiveViewMoves, 0);
    } else {
      syncLiveViewMoves();
    }
  }

  function observeFetchResponse(url, response) {
    if (!response || !response.ok || typeof response.clone !== 'function') return;
    let pathname = '';
    try {
      const origin = (typeof window !== 'undefined' && window.location && window.location.origin && window.location.origin !== 'null')
        ? window.location.origin
        : 'http://localhost';
      pathname = new URL(url, origin).pathname;
    } catch (_err) {
      pathname = typeof url === 'string' ? url.split('?')[0] : '';
    }
    if (pathname !== '/api/live' && pathname !== '/api/state') return;

    try {
      const cloned = response.clone();
      if (!cloned || typeof cloned.json !== 'function') return;
      Promise.resolve(cloned.json()).then(payload => {
        if (!payload || typeof payload !== 'object') return;
        if (pathname === '/api/live') lastLivePayload = payload;
        else if (pathname === '/api/state') lastStatePayload = payload;
        scheduleLiveSync();
      }).catch(() => {});
    } catch (_err) {
      // Passive telemetry observer must never interfere with fetch callers.
    }
  }

  function installFetchObserver() {
    if (fetchWrapped || typeof window === 'undefined' || typeof window.fetch !== 'function') return;
    const originalFetch = window.fetch;
    fetchWrapped = true;
    window.fetch = function moveTelemetryFetchWrapper(input, init) {
      const promise = originalFetch.apply(this, arguments);
      const url = typeof input === 'string' ? input : (input && typeof input.url === 'string' ? input.url : '');
      if (url && (url.includes('/api/live') || url.includes('/api/state')) && promise && typeof promise.then === 'function') {
        promise.then(res => observeFetchResponse(url, res), () => {});
      }
      return promise;
    };
  }

  function wrapGameExportPreview() {
    if (typeof window === 'undefined') return;
    const original = window.renderGameExportPreview;
    if (typeof original !== 'function' || original.__moveTelemetryWrapped) return;
    const wrapped = function wrappedRenderGameExportPreview(host, data) {
      const result = original.apply(this, arguments);
      try {
        renderReplaySection(host, data);
      } catch (_err) {
        // Keep export preview resilient even if replay telemetry rendering fails.
      }
      return result;
    };
    wrapped.__moveTelemetryWrapped = true;
    window.renderGameExportPreview = wrapped;
  }

  function findMoveTrigger(target) {
    if (!target) return null;
    if (typeof target.closest === 'function') {
      return target.closest('[data-telemetry-move]');
    }
    if (typeof target.getAttribute === 'function' && target.getAttribute('data-telemetry-move') !== null) {
      return target;
    }
    return null;
  }

  function findCloseTrigger(target) {
    if (!target) return null;
    if (typeof target.closest === 'function') {
      return target.closest('[data-telemetry-close]');
    }
    if (typeof target.getAttribute === 'function' && target.getAttribute('data-telemetry-close') !== null) {
      return target;
    }
    return null;
  }

  function handleDocumentClick(event) {
    const target = event && event.target;
    const closeBtn = findCloseTrigger(target);
    if (closeBtn) {
      event.preventDefault?.();
      const scopeId = closeBtn.getAttribute('data-telemetry-close');
      closeInspector(scopeId, { restoreFocus: true });
      return;
    }

    const moveBtn = findMoveTrigger(target);
    if (moveBtn) {
      if (suppressClickTarget && suppressClickTarget === moveBtn) {
        suppressClickTarget = null;
        return;
      }
      event.preventDefault?.();
      const scopeId = moveBtn.getAttribute('data-telemetry-scope');
      const idx = Number(moveBtn.getAttribute('data-telemetry-move'));
      selectMove(scopeId, idx, { toggle: true, triggerEl: moveBtn });
    }
  }

  function handleDocumentKeydown(event) {
    if (!event) return;
    if (event.key === 'Escape') {
      if (activeScopeId) {
        const closed = closeInspector(activeScopeId, { restoreFocus: true });
        if (closed) {
          event.preventDefault?.();
          event.stopPropagation?.();
        }
      }
      return;
    }

    if (event.key === 'Enter' || event.key === ' ' || event.key === 'Spacebar') {
      const moveBtn = findMoveTrigger(event.target);
      if (!moveBtn) return;
      event.preventDefault?.();
      suppressClickTarget = moveBtn;
      if (typeof setTimeout === 'function') {
        setTimeout(() => {
          if (suppressClickTarget === moveBtn) suppressClickTarget = null;
        }, 0);
      }
      const scopeId = moveBtn.getAttribute('data-telemetry-scope');
      const idx = Number(moveBtn.getAttribute('data-telemetry-move'));
      selectMove(scopeId, idx, { toggle: true, triggerEl: moveBtn });
    }
  }

  function attachHooks() {
    wrapGameExportPreview();
    if (hooksInstalled || typeof document === 'undefined' || typeof document.addEventListener !== 'function') return;
    hooksInstalled = true;
    document.addEventListener('click', handleDocumentClick);
    document.addEventListener('keydown', handleDocumentKeydown);
    syncLiveViewMoves();
  }

  function getState(scopeId) {
    const id = scopeId || activeScopeId;
    if (!id || !scopes.has(id)) {
      return { activeScopeId, open: false, selectedIndex: null, record: null };
    }
    const scope = scopes.get(id);
    const open = Boolean(scope.inspectorEl && !scope.inspectorEl.hidden);
    const record = scope.selectedIndex !== null ? scope.moves[scope.selectedIndex] || null : null;
    return {
      activeScopeId,
      scopeId: id,
      open,
      selectedIndex: scope.selectedIndex,
      record,
      moveCount: scope.moves.length,
    };
  }

  function reset() {
    for (const scopeId of Array.from(scopes.keys())) {
      closeInspector(scopeId, { restoreFocus: false });
    }
    scopes.clear();
    activeScopeId = null;
    lastLivePayload = null;
    lastStatePayload = null;
    suppressClickTarget = null;
  }

  installFetchObserver();

  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading' && typeof document.addEventListener === 'function') {
      document.addEventListener('DOMContentLoaded', attachHooks);
    } else {
      attachHooks();
      if (typeof document.addEventListener === 'function') {
        document.addEventListener('DOMContentLoaded', wrapGameExportPreview);
      }
    }
  }

  const api = Object.freeze({
    extractMoveTelemetry,
    extractGameMoves,
    parsePgnMoves,
    formatTelemetryView,
    renderLiveMoves,
    renderReplaySection,
    selectMove,
    closeInspector,
    getState,
    attachHooks,
    wrapGameExportPreview,
    reset,
  });

  if (typeof window !== 'undefined') {
    window.ArenaMoveTelemetry = api;
  }
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  }
})();
