/* Issue #834: Client-side per-model analytics digest (White/Black bias, terminations, opening repertoire). */
(function (root) {
  'use strict';

  const DEFAULT_TOP_OPENINGS = 3;

  const TERMINATION_KEYS = Object.freeze([
    'checkmate',
    'stalemate',
    'repetition',
    'move_limit',
    'illegal_or_timeout',
    'other',
  ]);

  const TERMINATION_LABELS = Object.freeze({
    checkmate: 'Mat / zbicie króla',
    stalemate: 'Pat',
    repetition: 'Powtórzenie',
    move_limit: 'Limit ruchów',
    illegal_or_timeout: 'Błąd / limit czasu',
    other: 'Inne',
  });

  // Safe hardcoded CSS theme-token fills (never accepts untrusted colors from input).
  const TERMINATION_COLORS = Object.freeze({
    checkmate: 'var(--ok)',
    stalemate: 'var(--am)',
    repetition: 'var(--ac)',
    move_limit: 'var(--ac-strong)',
    illegal_or_timeout: 'var(--dn)',
    other: 'var(--mu)',
  });

  let currentGames = [];
  let currentAnalytics = null;
  let fetchWrapped = false;
  let hooksInstalled = false;

  function round1(value) {
    return Math.round(value * 10) / 10;
  }

  function cleanModelName(value) {
    if (typeof value !== 'string') return null;
    const trimmed = value.trim();
    return trimmed ? trimmed : null;
  }

  function getWhiteModel(game) {
    if (!game || typeof game !== 'object') return null;
    return (
      cleanModelName(game.white_model) ||
      cleanModelName(game.white) ||
      cleanModelName(game.whiteModel) ||
      null
    );
  }

  function getBlackModel(game) {
    if (!game || typeof game !== 'object') return null;
    return (
      cleanModelName(game.black_model) ||
      cleanModelName(game.black) ||
      cleanModelName(game.blackModel) ||
      null
    );
  }

  function parseGameResult(rawResult) {
    if (typeof rawResult !== 'string') return null;
    const normalized = rawResult.trim().toLowerCase();
    if (normalized === '1-0' || normalized === 'white') {
      return { scoreWhite: 1, scoreBlack: 0, winner: 'white', label: '1-0' };
    }
    if (normalized === '0-1' || normalized === 'black') {
      return { scoreWhite: 0, scoreBlack: 1, winner: 'black', label: '0-1' };
    }
    if (
      normalized === '1/2-1/2' ||
      normalized === '0.5-0.5' ||
      normalized === '½-½' ||
      normalized === 'draw'
    ) {
      return { scoreWhite: 0.5, scoreBlack: 0.5, winner: 'draw', label: '1/2-1/2' };
    }
    return null;
  }

  function isUnresolvedGame(game) {
    if (!game || typeof game !== 'object') return true;
    const adj = typeof game.adjudication_status === 'string'
      ? game.adjudication_status.trim().toLowerCase()
      : '';
    if (adj === 'unresolved') return true;
    const status = typeof game.status === 'string' ? game.status.trim().toLowerCase() : '';
    if (status === 'unresolved') return true;
    return false;
  }

  function extractPgnHeader(pgn, tagName) {
    if (typeof pgn !== 'string' || !pgn) return '';
    const re = new RegExp('\\[' + tagName + '\\s+"([^"]*)"\\]', 'i');
    const match = re.exec(pgn);
    return match ? match[1].trim() : '';
  }

  function extractTerminationText(game) {
    if (typeof game === 'string') return game.trim();
    if (!game || typeof game !== 'object') return '';
    const parts = [];
    const directKeys = [
      'termination',
      'termination_reason',
      'end_reason',
      'reason',
      'adjudication_reason',
      'failure_reason',
    ];
    for (let i = 0; i < directKeys.length; i += 1) {
      const val = game[directKeys[i]];
      if (typeof val === 'string' && val.trim()) {
        parts.push(val.trim());
      }
    }
    if (game.adjudication && typeof game.adjudication === 'object') {
      for (const k of ['termination', 'reason', 'status']) {
        if (typeof game.adjudication[k] === 'string' && game.adjudication[k].trim()) {
          parts.push(game.adjudication[k].trim());
        }
      }
    }
    if (typeof game.adjudication_json === 'string' && game.adjudication_json.trim()) {
      try {
        const parsed = JSON.parse(game.adjudication_json);
        if (parsed && typeof parsed === 'object') {
          for (const k of ['termination', 'reason', 'status']) {
            if (typeof parsed[k] === 'string' && parsed[k].trim()) {
              parts.push(parsed[k].trim());
            }
          }
        }
      } catch (_err) {
        // Ignore malformed adjudication JSON.
      }
    }
    const pgn = typeof game.pgn === 'string'
      ? game.pgn
      : typeof game.pgn_with_metadata === 'string'
        ? game.pgn_with_metadata
        : '';
    if (pgn) {
      const termHeader = extractPgnHeader(pgn, 'Termination');
      if (termHeader) parts.push(termHeader);
    }
    return parts.join(' ');
  }

  /**
   * Pure classifier: maps a game's termination / adjudication / failure signals
   * to one of the 6 canonical termination categories.
   */
  function classifyTermination(game) {
    const raw = extractTerminationText(game).toLowerCase();

    if (raw) {
      if (/\bstale[\s_-]?mate\b|\bpat\b/.test(raw)) {
        return 'stalemate';
      }
      if (
        /illegal|forfeit|time[\s_-]?out|timed[\s_-]?out|time[\s_-]?limit|disqualif|invalid[\s_-]?move|forbidden|crash|exception|nielegaln|limit czasu|przekroczon\w* czas|błąd|blad/.test(
          raw
        )
      ) {
        return 'illegal_or_timeout';
      }
      if (
        /check[\s_-]?mate|king[\s_-]?captur|capture[\s_-]?king|zbicie kr[oó]la|szach[\s-]?mat|\bmate\b|\bmat\b/.test(
          raw
        )
      ) {
        return 'checkmate';
      }
      if (/repetition|threefold|fivefold|3[\s-]?fold|5[\s-]?fold|powt[oó]rzen/.test(raw)) {
        return 'repetition';
      }
      if (
        /move[\s_-]?limit|max[\s_-]?moves|max[\s_-]?plies|ply[\s_-]?limit|fifty|seventy[\s_-]?five|50[\s-]?move|75[\s-]?move|limit ruch/.test(
          raw
        )
      ) {
        return 'move_limit';
      }
    }

    if (game && typeof game === 'object') {
      if (typeof game.failure_reason === 'string' && game.failure_reason.trim()) {
        return 'illegal_or_timeout';
      }
      const pgn = typeof game.pgn === 'string'
        ? game.pgn
        : typeof game.pgn_with_metadata === 'string'
          ? game.pgn_with_metadata
          : '';
      if (pgn && /#(\s+(1-0|0-1))?\s*$/.test(pgn.trim())) {
        return 'checkmate';
      }
    }

    return 'other';
  }

  function extractPlies(game) {
    if (!game || typeof game !== 'object') return null;
    for (const key of ['plies', 'move_count', 'moveCount', 'moves']) {
      const val = game[key];
      if (typeof val === 'number' && Number.isFinite(val) && val >= 0) {
        return val;
      }
      if (Array.isArray(val)) {
        return val.length;
      }
    }
    return null;
  }

  function extractMoveInput(game) {
    if (!game || typeof game !== 'object') return null;
    for (const key of ['moves', 'move_list', 'uci_moves', 'move_telemetry']) {
      const val = game[key];
      if (Array.isArray(val) && val.length > 0) return val;
    }
    for (const key of ['pgn', 'pgn_with_metadata', 'moves']) {
      const val = game[key];
      if (typeof val === 'string' && val.trim()) return val.trim();
    }
    return null;
  }

  function normalizeOpeningResult(res) {
    if (!res) return null;
    if (typeof res === 'string') {
      const text = res.trim();
      if (!text) return null;
      return { eco: '', name: text, plName: text };
    }
    if (typeof res === 'object') {
      const eco = typeof res.eco === 'string' ? res.eco.trim() : '';
      const name = typeof res.name === 'string' ? res.name.trim() : '';
      const plName = typeof res.plName === 'string'
        ? res.plName.trim()
        : typeof res.pl_name === 'string'
          ? res.pl_name.trim()
          : '';
      const effectiveName = name || plName || eco;
      if (!effectiveName) return null;
      return {
        eco,
        name: effectiveName,
        plName: plName || effectiveName,
      };
    }
    return null;
  }

  function resolveGameOpening(game, classifyOpeningFn) {
    if (!game || typeof game !== 'object') return null;
    if (typeof classifyOpeningFn === 'function') {
      const moveInput = extractMoveInput(game);
      if (moveInput !== null) {
        try {
          const classified = normalizeOpeningResult(classifyOpeningFn(moveInput, game));
          if (classified) return classified;
        } catch (_err) {
          // Ignore opening classifier failure so analytics stay resilient.
        }
      }
    }
    if (game.opening) {
      const direct = normalizeOpeningResult(game.opening);
      if (direct) return direct;
    }
    const eco = typeof game.eco === 'string' ? game.eco.trim() : '';
    const openingName = typeof game.opening_name === 'string' ? game.opening_name.trim() : '';
    if (eco || openingName) {
      return normalizeOpeningResult({ eco, name: openingName || eco, plName: openingName || eco });
    }
    return null;
  }

  function makeEmptyColorSplit() {
    return { games: 0, wins: 0, draws: 0, losses: 0, score: 0, scorePct: null };
  }

  function makeEmptyTerminations() {
    return {
      checkmate: 0,
      stalemate: 0,
      repetition: 0,
      move_limit: 0,
      illegal_or_timeout: 0,
      other: 0,
    };
  }

  function finalizeColorSplit(split) {
    const score = round1(split.wins + 0.5 * split.draws);
    return {
      games: split.games,
      wins: split.wins,
      draws: split.draws,
      losses: split.losses,
      score,
      scorePct: split.games > 0 ? round1((score / split.games) * 100) : null,
    };
  }

  /**
   * Pure per-model analytics digest over completed games.
   * Computes W/D/L, White/Black splits + colorBiasPct, avgPlies, decisiveRatePct,
   * termination breakdown, and top openings (default top 3).
   */
  function computeModelAnalytics(games, options) {
    const opts = options && typeof options === 'object' ? options : {};
    const includeSelfPlay = opts.includeSelfPlay === true;
    const topOpeningsLimit =
      typeof opts.topOpeningsLimit === 'number' &&
      Number.isInteger(opts.topOpeningsLimit) &&
      opts.topOpeningsLimit > 0
        ? opts.topOpeningsLimit
        : DEFAULT_TOP_OPENINGS;

    const classifyOpeningFn =
      typeof opts.classifyOpening === 'function'
        ? opts.classifyOpening
        : root &&
            typeof root === 'object' &&
            root.ArenaEcoOpenings &&
            typeof root.ArenaEcoOpenings.classifyOpening === 'function'
          ? root.ArenaEcoOpenings.classifyOpening
          : null;

    if (!Array.isArray(games) || games.length === 0) {
      return {
        totalGames: 0,
        models: [],
        entries: [],
        byModel: Object.create(null),
      };
    }

    const stateByModel = Object.create(null);
    let totalGames = 0;

    function ensureModel(name) {
      if (!Object.prototype.hasOwnProperty.call(stateByModel, name)) {
        stateByModel[name] = {
          model: name,
          games: 0,
          wins: 0,
          draws: 0,
          losses: 0,
          asWhite: makeEmptyColorSplit(),
          asBlack: makeEmptyColorSplit(),
          pliesSum: 0,
          pliesSamples: 0,
          terminations: makeEmptyTerminations(),
          openings: Object.create(null),
        };
      }
      return stateByModel[name];
    }

    function recordSide(state, color, outcome, plies, termination, opening) {
      state.games += 1;
      const split = color === 'white' ? state.asWhite : state.asBlack;
      split.games += 1;

      if (outcome === 'win') {
        state.wins += 1;
        split.wins += 1;
      } else if (outcome === 'loss') {
        state.losses += 1;
        split.losses += 1;
      } else {
        state.draws += 1;
        split.draws += 1;
      }

      if (plies !== null) {
        state.pliesSum += plies;
        state.pliesSamples += 1;
      }

      if (Object.prototype.hasOwnProperty.call(state.terminations, termination)) {
        state.terminations[termination] += 1;
      } else {
        state.terminations.other += 1;
      }

      if (opening) {
        const key = (opening.eco ? opening.eco + '|' : '') + opening.name;
        if (!Object.prototype.hasOwnProperty.call(state.openings, key)) {
          state.openings[key] = {
            eco: opening.eco,
            name: opening.name,
            plName: opening.plName,
            games: 0,
            wins: 0,
            draws: 0,
            losses: 0,
          };
        }
        const rec = state.openings[key];
        rec.games += 1;
        if (outcome === 'win') rec.wins += 1;
        else if (outcome === 'loss') rec.losses += 1;
        else rec.draws += 1;
      }
    }

    for (let i = 0; i < games.length; i += 1) {
      const game = games[i];
      if (isUnresolvedGame(game)) continue;
      const parsed = parseGameResult(game.result);
      if (!parsed) continue;
      const white = getWhiteModel(game);
      const black = getBlackModel(game);
      if (!white || !black) continue;
      if (!includeSelfPlay && white === black) continue;

      totalGames += 1;
      const plies = extractPlies(game);
      const termination = classifyTermination(game);
      const opening = resolveGameOpening(game, classifyOpeningFn);

      const whiteOutcome =
        parsed.winner === 'white' ? 'win' : parsed.winner === 'black' ? 'loss' : 'draw';
      const blackOutcome =
        parsed.winner === 'black' ? 'win' : parsed.winner === 'white' ? 'loss' : 'draw';

      const wState = ensureModel(white);
      recordSide(wState, 'white', whiteOutcome, plies, termination, opening);

      const bState = ensureModel(black);
      recordSide(bState, 'black', blackOutcome, plies, termination, opening);
    }

    const entries = Object.keys(stateByModel).map(function (name) {
      const s = stateByModel[name];
      const asWhite = finalizeColorSplit(s.asWhite);
      const asBlack = finalizeColorSplit(s.asBlack);
      const score = round1(s.wins + 0.5 * s.draws);
      const scorePct = s.games > 0 ? round1((score / s.games) * 100) : null;
      const decisiveGames = s.wins + s.losses;
      const decisiveRatePct = s.games > 0 ? round1((decisiveGames / s.games) * 100) : null;
      const drawRatePct = s.games > 0 ? round1((s.draws / s.games) * 100) : null;
      const colorBiasPct =
        asWhite.scorePct !== null && asBlack.scorePct !== null
          ? round1(asWhite.scorePct - asBlack.scorePct)
          : null;
      const avgPlies = s.pliesSamples > 0 ? round1(s.pliesSum / s.pliesSamples) : null;

      const openingList = Object.keys(s.openings).map(function (key) {
        const rec = s.openings[key];
        const opScore = rec.wins + 0.5 * rec.draws;
        return {
          eco: rec.eco,
          name: rec.name,
          plName: rec.plName,
          games: rec.games,
          wins: rec.wins,
          draws: rec.draws,
          losses: rec.losses,
          scorePct: rec.games > 0 ? round1((opScore / rec.games) * 100) : 0,
        };
      });

      openingList.sort(function (a, b) {
        if (b.games !== a.games) return b.games - a.games;
        if (b.scorePct !== a.scorePct) return b.scorePct - a.scorePct;
        if (a.eco !== b.eco) return a.eco.localeCompare(b.eco);
        return a.name.localeCompare(b.name);
      });

      return {
        model: s.model,
        games: s.games,
        wins: s.wins,
        draws: s.draws,
        losses: s.losses,
        score,
        scorePct,
        decisiveGames,
        decisiveRatePct,
        drawRatePct,
        asWhite,
        asBlack,
        colorBiasPct,
        avgPlies,
        avgMoves: avgPlies,
        terminations: Object.assign(makeEmptyTerminations(), s.terminations),
        topOpenings: openingList.slice(0, topOpeningsLimit),
      };
    });

    entries.sort(function (a, b) {
      if (b.games !== a.games) return b.games - a.games;
      const aPct = a.scorePct === null ? -1 : a.scorePct;
      const bPct = b.scorePct === null ? -1 : b.scorePct;
      if (bPct !== aPct) return bPct - aPct;
      return a.model.localeCompare(b.model);
    });

    const byModel = Object.create(null);
    const models = [];
    for (let i = 0; i < entries.length; i += 1) {
      const item = entries[i];
      models.push(item.model);
      byModel[item.model] = item;
    }

    return {
      totalGames,
      models,
      entries,
      byModel,
    };
  }

  function escapeXml(value) {
    return String(value ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function formatSignedPct(value) {
    if (typeof value !== 'number' || !Number.isFinite(value)) return '—';
    if (Math.abs(value) < 0.05) return '0.0 pp';
    return (value > 0 ? '+' : '') + value.toFixed(1) + ' pp';
  }

  function normalizeBreakdown(input) {
    const source =
      input && typeof input === 'object' && input.terminations && typeof input.terminations === 'object'
        ? input.terminations
        : input && typeof input === 'object'
          ? input
          : {};
    const out = makeEmptyTerminations();
    let total = 0;
    for (let i = 0; i < TERMINATION_KEYS.length; i += 1) {
      const key = TERMINATION_KEYS[i];
      const raw = source[key];
      const val = typeof raw === 'number' && Number.isFinite(raw) && raw > 0 ? Math.floor(raw) : 0;
      out[key] = val;
      total += val;
    }
    return { counts: out, total };
  }

  /**
   * Pure responsive horizontal bar chart SVG for termination breakdown.
   * Strictly escapes all XML text/attributes and uses only hardcoded theme-token colors.
   */
  function buildTerminationSvg(breakdown, options) {
    const opts = options && typeof options === 'object' ? options : {};
    const normalized = normalizeBreakdown(breakdown);
    const counts = normalized.counts;
    const total = normalized.total;

    const modelName =
      typeof opts.model === 'string' && opts.model.trim()
        ? opts.model.trim()
        : breakdown && typeof breakdown === 'object' && typeof breakdown.model === 'string' && breakdown.model.trim()
          ? breakdown.model.trim()
          : '';
    const titleText =
      typeof opts.title === 'string' && opts.title.trim()
        ? opts.title.trim()
        : modelName
          ? 'Rozkład zakończeń — ' + modelName
          : 'Rozkład zakończeń partii';

    const customLabels = opts.labels && typeof opts.labels === 'object' ? opts.labels : null;

    const width =
      typeof opts.width === 'number' && Number.isFinite(opts.width) && opts.width >= 320 && opts.width <= 1200
        ? Math.round(opts.width)
        : 560;
    const padX = 16;
    const headerY = 24;
    const labelW = 148;
    const valueW = 92;
    const barX = padX + labelW;
    const barW = Math.max(80, width - padX * 2 - labelW - valueW);
    const rowStartY = 44;
    const rowStep = 28;
    const barH = 16;

    if (total === 0) {
      const emptyHeight = 112;
      const ariaEmpty = titleText + '. Brak danych zakończeń.';
      return (
        '<svg class="model-analytics-svg" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ' +
        width +
        ' ' +
        emptyHeight +
        '" width="100%" preserveAspectRatio="xMidYMid meet" role="img" aria-label="' +
        escapeXml(ariaEmpty) +
        '">' +
        '<rect x="0" y="0" width="' + width + '" height="' + emptyHeight + '" rx="10" style="fill:var(--s1)"/>' +
        '<text x="' + padX + '" y="' + headerY + '" font-size="12" font-weight="700" font-family="Inter,system-ui,sans-serif" style="fill:var(--tx)">' +
        escapeXml(titleText) +
        '</text>' +
        '<text x="' + round1(width / 2) + '" y="68" text-anchor="middle" font-size="13" font-family="Inter,system-ui,sans-serif" style="fill:var(--tx-2)">Brak danych o zakończeniach partii.</text>' +
        '</svg>'
      );
    }

    const height = rowStartY + TERMINATION_KEYS.length * rowStep + 14;
    let rowsMarkup = '';
    const summaryParts = [];

    for (let i = 0; i < TERMINATION_KEYS.length; i += 1) {
      const key = TERMINATION_KEYS[i];
      const count = counts[key];
      const pct = round1((count / total) * 100);
      const label =
        customLabels && typeof customLabels[key] === 'string' && customLabels[key].trim()
          ? customLabels[key].trim()
          : TERMINATION_LABELS[key];
      const fill = TERMINATION_COLORS[key];
      const y = rowStartY + i * rowStep;
      const fillWidth = count > 0 ? Math.max(4, round1((count / total) * barW)) : 0;
      const valueText = count + ' (' + pct.toFixed(1) + '%)';
      const tip = label + ': ' + count + ' z ' + total + ' (' + pct.toFixed(1) + '%)';

      if (count > 0) {
        summaryParts.push(label + ' ' + count + ' (' + pct.toFixed(1) + '%)');
      }

      rowsMarkup +=
        '<g class="model-analytics-svg__row" data-termination="' + escapeXml(key) + '">' +
        '<title>' + escapeXml(tip) + '</title>' +
        '<text x="' + (barX - 10) + '" y="' + (y + 12) + '" text-anchor="end" font-size="11" font-family="Inter,system-ui,sans-serif" style="fill:var(--tx-2)">' +
        escapeXml(label) +
        '</text>' +
        '<rect x="' + barX + '" y="' + y + '" width="' + barW + '" height="' + barH + '" rx="4" style="fill:var(--s2);stroke:var(--ln)" stroke-width="1"/>' +
        (fillWidth > 0
          ? '<rect class="model-analytics-svg__bar" x="' + barX + '" y="' + y + '" width="' + fillWidth + '" height="' + barH + '" rx="4" style="fill:' + fill + '"/>'
          : '') +
        '<text x="' + (width - padX) + '" y="' + (y + 12) + '" text-anchor="end" font-size="11" font-family="ui-monospace,SFMono-Regular,Menlo,monospace" style="fill:var(--tx)">' +
        escapeXml(valueText) +
        '</text>' +
        '</g>';
    }

    const ariaLabel =
      titleText +
      ' (łącznie ' +
      total +
      '): ' +
      (summaryParts.length ? summaryParts.join(', ') : 'brak') +
      '.';

    return (
      '<svg class="model-analytics-svg" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ' +
      width +
      ' ' +
      height +
      '" width="100%" preserveAspectRatio="xMidYMid meet" role="img" aria-label="' +
      escapeXml(ariaLabel) +
      '">' +
      '<rect x="0" y="0" width="' + width + '" height="' + height + '" rx="10" style="fill:var(--s1)"/>' +
      '<text x="' + padX + '" y="' + headerY + '" font-size="12" font-weight="700" font-family="Inter,system-ui,sans-serif" style="fill:var(--tx)">' +
      escapeXml(titleText) +
      '</text>' +
      '<text x="' + (width - padX) + '" y="' + headerY + '" text-anchor="end" font-size="11" font-family="Inter,system-ui,sans-serif" style="fill:var(--tx-2)">' +
      escapeXml('n = ' + total) +
      '</text>' +
      rowsMarkup +
      '</svg>'
    );
  }

  // --- Safe DOM rendering (strictly createElement + textContent + DOMParser, zero raw HTML sinks) ---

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

  function renderSvgInto(host, svgMarkup) {
    if (!host || typeof document === 'undefined') return;
    clearChildren(host);
    if (typeof DOMParser === 'function') {
      try {
        const parsed = new DOMParser().parseFromString(svgMarkup, 'image/svg+xml');
        const rootEl = parsed && parsed.documentElement;
        if (rootEl && rootEl.tagName && rootEl.tagName.toLowerCase() === 'svg') {
          const imported =
            typeof document.importNode === 'function' ? document.importNode(rootEl, true) : rootEl;
          host.appendChild(imported);
          return;
        }
      } catch (_err) {
        // Fallback below if XML parsing fails in a non-browser test harness.
      }
    }
    host.appendChild(createEl('p', 'notice', 'Podgląd wykresu zakończeń wymaga obsługi SVG w przeglądarce.'));
  }

  function populateSelect(selectEl, models, preferredValue, placeholder) {
    if (!selectEl || typeof document === 'undefined') return '';
    clearChildren(selectEl);
    if (!models.length) {
      const opt = createEl('option', null, placeholder);
      opt.value = '';
      selectEl.appendChild(opt);
      selectEl.value = '';
      return '';
    }
    for (let i = 0; i < models.length; i += 1) {
      const model = models[i];
      const opt = createEl('option', null, model);
      opt.value = model;
      selectEl.appendChild(opt);
    }
    const chosen = models.includes(preferredValue) ? preferredValue : models[0];
    selectEl.value = chosen;
    return chosen;
  }

  function makeMetricCard(label, value, sub, toneClass) {
    const card = createEl('div', 'model-analytics__metric' + (toneClass ? ' ' + toneClass : ''));
    card.appendChild(createEl('span', 'model-analytics__metric-label', label));
    card.appendChild(createEl('strong', 'model-analytics__metric-value', value));
    if (sub) {
      card.appendChild(createEl('span', 'model-analytics__metric-sub', sub));
    }
    return card;
  }

  function formatColorSplitText(split) {
    if (!split || split.games === 0) return '0 partii';
    return (
      split.wins +
      '-' +
      split.draws +
      '-' +
      split.losses +
      ' (' +
      (split.scorePct !== null ? split.scorePct.toFixed(1) + '%' : '—') +
      ')'
    );
  }

  function renderSelectedModel(modelName) {
    if (typeof document === 'undefined') return null;
    const digestEl = document.getElementById('model-analytics-digest');
    const chartEl = document.getElementById('model-analytics-chart');
    const openingsEl = document.getElementById('model-analytics-openings');

    const analytics = currentAnalytics || computeModelAnalytics(currentGames);
    const entry = modelName && analytics.byModel ? analytics.byModel[modelName] || null : null;

    if (digestEl) {
      clearChildren(digestEl);
      if (!entry) {
        digestEl.appendChild(
          createEl(
            'p',
            'model-analytics__empty',
            'Wybierz model powyżej po załadowaniu zakończonych partii, aby zobaczyć analizę kolorów, długości partii i skuteczności.'
          )
        );
      } else {
        const header = createEl('div', 'model-analytics__model-header');
        header.appendChild(createEl('strong', 'model-analytics__model-name', entry.model));
        header.appendChild(
          createEl(
            'span',
            'model-analytics__score-badge',
            'Wynik: ' +
              (entry.scorePct !== null ? entry.scorePct.toFixed(1) + '%' : '—') +
              ' (' +
              entry.wins +
              '-' +
              entry.draws +
              '-' +
              entry.losses +
              ')'
          )
        );
        digestEl.appendChild(header);

        const grid = createEl('div', 'model-analytics__metrics');
        grid.appendChild(
          makeMetricCard(
            'Białe (W-R-P)',
            formatColorSplitText(entry.asWhite),
            entry.asWhite.games + ' partii',
            ''
          )
        );
        grid.appendChild(
          makeMetricCard(
            'Czarne (W-R-P)',
            formatColorSplitText(entry.asBlack),
            entry.asBlack.games + ' partii',
            ''
          )
        );
        const biasTone =
          entry.colorBiasPct === null
            ? ''
            : entry.colorBiasPct > 5
              ? 'model-analytics__metric--pos'
              : entry.colorBiasPct < -5
                ? 'model-analytics__metric--neg'
                : '';
        const biasSub =
          entry.colorBiasPct === null
            ? 'wymaga partii obiema stronami'
            : entry.colorBiasPct > 0.05
              ? 'przewaga białymi'
              : entry.colorBiasPct < -0.05
                ? 'przewaga czarnymi'
                : 'równowaga kolorów';
        grid.appendChild(
          makeMetricCard(
            'Różnica kolorów (B − C)',
            formatSignedPct(entry.colorBiasPct),
            biasSub,
            biasTone
          )
        );
        grid.appendChild(
          makeMetricCard(
            'Śr. długość partii',
            entry.avgPlies !== null ? entry.avgPlies.toFixed(1) + ' półruchów' : '—',
            entry.avgPlies !== null ? '≈ ' + round1(entry.avgPlies / 2).toFixed(1) + ' pełnych ruchów' : 'brak danych',
            ''
          )
        );
        grid.appendChild(
          makeMetricCard(
            'Rozstrzygnięcia',
            entry.decisiveRatePct !== null ? entry.decisiveRatePct.toFixed(1) + '%' : '—',
            'remisy: ' + (entry.drawRatePct !== null ? entry.drawRatePct.toFixed(1) + '%' : '—'),
            ''
          )
        );
        digestEl.appendChild(grid);
      }
    }

    if (chartEl) {
      const svg = entry
        ? buildTerminationSvg(entry.terminations, { model: entry.model })
        : buildTerminationSvg(makeEmptyTerminations(), { title: 'Rozkład zakończeń partii' });
      renderSvgInto(chartEl, svg);
    }

    if (openingsEl) {
      clearChildren(openingsEl);
      openingsEl.appendChild(createEl('strong', 'model-analytics__section-title', 'Top 3 debiuty ECO'));
      if (!entry || entry.topOpenings.length === 0) {
        openingsEl.appendChild(
          createEl(
            'p',
            'model-analytics__empty',
            entry
              ? 'Brak rozpoznanych debiutów ECO (lista /api/games nie zawiera zapisu ruchów PGN/UCI).'
              : 'Repertuar debiutów pojawi się po wybraniu modelu z rozpoznanymi otwarciami.'
          )
        );
      } else {
        const list = createEl('ul', 'model-analytics__openings-list');
        for (let i = 0; i < entry.topOpenings.length; i += 1) {
          const op = entry.topOpenings[i];
          const li = createEl('li', 'model-analytics__opening-item');
          const titleLabel = (op.eco ? op.eco + ' · ' : '') + op.plName;
          li.appendChild(createEl('span', 'model-analytics__opening-name', titleLabel));
          li.appendChild(
            createEl(
              'span',
              'model-analytics__opening-stats',
              op.games +
                ' partii · ' +
                op.wins +
                '-' +
                op.draws +
                '-' +
                op.losses +
                ' (' +
                op.scorePct.toFixed(1) +
                '%)'
            )
          );
          list.appendChild(li);
        }
        openingsEl.appendChild(list);
      }
    }

    return entry;
  }

  function renderPanelUI() {
    if (typeof document === 'undefined') return null;
    const statusEl = document.getElementById('model-analytics-status');
    const selectEl = document.getElementById('model-analytics-select');

    const analytics = currentAnalytics || computeModelAnalytics(currentGames);
    currentAnalytics = analytics;

    const prev = selectEl ? selectEl.value : '';
    const chosen = populateSelect(selectEl, analytics.models, prev, 'Brak modeli');

    if (statusEl) {
      if (analytics.totalGames > 0) {
        statusEl.textContent =
          'Analiza ' +
          analytics.models.length +
          ' modeli na podstawie ' +
          analytics.totalGames +
          ' zakończonych partii (wyłącznie po stronie przeglądarki).';
      } else {
        statusEl.textContent =
          'Brak zakończonych partii między różnymi modelami. Karta zaktualizuje się automatycznie po załadowaniu /api/games.';
      }
    }

    const selectedEntry = renderSelectedModel(chosen);
    return { analytics, selected: selectedEntry };
  }

  function updateFromGames(games, options) {
    currentGames = Array.isArray(games) ? games.slice() : [];
    currentAnalytics = computeModelAnalytics(currentGames, options);
    return renderPanelUI();
  }

  async function loadFromApi() {
    if (typeof fetch !== 'function') return null;
    try {
      const res = await fetch('/api/games', { cache: 'no-store' });
      if (!res || !res.ok) return null;
      const payload = await res.json();
      if (Array.isArray(payload)) {
        return updateFromGames(payload);
      }
    } catch (_err) {
      // Passive loader never breaks panel flow.
    }
    return null;
  }

  function observeFetchResponse(url, method, response) {
    if (!response || !response.ok || typeof response.clone !== 'function') return;
    if (method && method.toUpperCase() !== 'GET') return;
    let pathname = '';
    try {
      const origin =
        typeof window !== 'undefined' &&
        window.location &&
        window.location.origin &&
        window.location.origin !== 'null'
          ? window.location.origin
          : 'http://localhost';
      pathname = new URL(url, origin).pathname;
    } catch (_err) {
      pathname = typeof url === 'string' ? url.split('?')[0] : '';
    }
    if (pathname !== '/api/games') return;

    try {
      const cloned = response.clone();
      if (!cloned || typeof cloned.json !== 'function') return;
      Promise.resolve(cloned.json())
        .then(function (payload) {
          if (Array.isArray(payload)) {
            updateFromGames(payload);
          }
        })
        .catch(function () {});
    } catch (_err) {
      // Never interfere with fetch callers.
    }
  }

  function installFetchObserver() {
    if (fetchWrapped || typeof window === 'undefined' || typeof window.fetch !== 'function') return;
    const originalFetch = window.fetch;
    fetchWrapped = true;
    window.fetch = function modelAnalyticsFetchWrapper(input, init) {
      const promise = originalFetch.apply(this, arguments);
      const url =
        typeof input === 'string'
          ? input
          : input && typeof input.url === 'string'
            ? input.url
            : '';
      const method =
        (init && init.method) ||
        (input && typeof input === 'object' && input.method) ||
        'GET';
      if (url && url.includes('/api/games') && promise && typeof promise.then === 'function') {
        promise.then(
          function (res) {
            observeFetchResponse(url, method, res);
          },
          function () {}
        );
      }
      return promise;
    };
  }

  function positionPanelAfterElo() {
    if (typeof document === 'undefined') return;
    const viewHistory = document.getElementById('view-history');
    const panel = document.getElementById('model-analytics-panel');
    if (viewHistory && panel && panel.parentNode === viewHistory) {
      viewHistory.appendChild(panel);
    }
  }

  function installHooks() {
    if (hooksInstalled || typeof document === 'undefined') return;
    hooksInstalled = true;

    positionPanelAfterElo();
    installFetchObserver();

    const selectEl = document.getElementById('model-analytics-select');
    if (selectEl) {
      selectEl.addEventListener('change', function () {
        renderSelectedModel(selectEl.value);
      });
    }

    renderPanelUI();
  }

  const api = {
    DEFAULT_TOP_OPENINGS,
    TERMINATION_KEYS,
    TERMINATION_LABELS,
    classifyTermination,
    computeModelAnalytics,
    buildTerminationSvg,
    escapeXml,
    updateFromGames,
    loadFromApi,
    installHooks,
  };

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  }
  if (root && typeof root === 'object') {
    root.ArenaModelAnalytics = api;
  }

  // Install passive fetch observer immediately so initial arena.js /api/games load is captured.
  installFetchObserver();

  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', installHooks, { once: true });
    } else {
      installHooks();
    }
  }
})(typeof window !== 'undefined' ? window : globalThis);
