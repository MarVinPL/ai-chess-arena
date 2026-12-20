/* Issue #675: Client-side Elo rating history SVG chart and 1-vs-1 model comparator. */
(function (root) {
  'use strict';

  const DEFAULT_INITIAL_ELO = 1500;
  const DEFAULT_K_FACTOR = 32;
  const DEFAULT_MAX_SERIES = 6;
  const DEFAULT_RECENT_LIMIT = 8;

  const SERIES_PALETTE = Object.freeze([
    '#35d2c0',
    '#f2b65e',
    '#7aa8ff',
    '#ff7b89',
    '#a8e06c',
    '#d79bff',
    '#5ad2f4',
    '#ff9f68',
  ]);

  // #752: every series also differs by line style, never by colour alone.
  const SERIES_DASHES = Object.freeze([
    '',
    '8 5',
    '2 4',
    '12 4 2 4',
    '4 4',
    '14 6',
    '2 4 2 8',
    '8 3 2 3 2 3',
  ]);

  let currentGames = [];
  let currentHistory = null;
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
    if (status === 'failed' || status === 'unresolved') return true;
    return false;
  }

  function extractTimestampMs(game) {
    if (!game || typeof game !== 'object') return null;
    const raw = game.created_at ?? game.started_at ?? game.ended_at ?? game.timestamp ?? null;
    if (typeof raw === 'number' && Number.isFinite(raw)) {
      return raw > 1e12 ? raw : raw * 1000;
    }
    if (typeof raw === 'string' && raw.trim()) {
      const parsed = Date.parse(raw.trim());
      if (Number.isFinite(parsed)) return parsed;
    }
    return null;
  }

  function extractTimestampLabel(game) {
    if (!game || typeof game !== 'object') return null;
    const raw = game.created_at ?? game.started_at ?? game.ended_at ?? null;
    if (typeof raw === 'string' && raw.trim()) return raw.trim();
    if (typeof raw === 'number' && Number.isFinite(raw)) {
      const ms = raw > 1e12 ? raw : raw * 1000;
      try {
        return new Date(ms).toISOString();
      } catch (_err) {
        return null;
      }
    }
    return null;
  }

  function extractNumericId(game) {
    if (!game || typeof game !== 'object') return null;
    if (game.id === undefined || game.id === null || game.id === '') return null;
    const num = Number(game.id);
    return Number.isFinite(num) ? num : null;
  }

  function extractMoveCount(game) {
    if (!game || typeof game !== 'object') return null;
    for (const key of ['move_count', 'moves', 'moveCount', 'plies']) {
      const val = game[key];
      if (typeof val === 'number' && Number.isFinite(val) && val >= 0) return val;
      if (Array.isArray(val)) return val.length;
    }
    return null;
  }

  function extractAvgSeconds(game) {
    if (!game || typeof game !== 'object') return null;
    for (const key of ['avg_seconds', 'avg_move_seconds', 'avgSeconds']) {
      const val = game[key];
      if (typeof val === 'number' && Number.isFinite(val) && val >= 0) return val;
    }
    return null;
  }

  function sortGamesChronologically(games) {
    if (!Array.isArray(games) || games.length === 0) return [];
    const indexed = [];
    for (let i = 0; i < games.length; i += 1) {
      const game = games[i];
      if (!game || typeof game !== 'object') continue;
      indexed.push({
        game,
        index: i,
        ts: extractTimestampMs(game),
        id: extractNumericId(game),
      });
    }
    indexed.sort(function (a, b) {
      if (a.ts !== null && b.ts !== null && a.ts !== b.ts) {
        return a.ts - b.ts;
      }
      if (a.id !== null && b.id !== null && a.id !== b.id) {
        return a.id - b.id;
      }
      if (a.ts !== null && b.ts === null) return -1;
      if (a.ts === null && b.ts !== null) return 1;
      if (a.id !== null && b.id === null) return -1;
      if (a.id === null && b.id !== null) return 1;
      return a.index - b.index;
    });
    return indexed.map(function (item) {
      return item.game;
    });
  }

  function expectedScore(ratingA, ratingB) {
    return 1 / (1 + Math.pow(10, (ratingB - ratingA) / 400));
  }

  /**
   * Pure deterministic Elo simulation over completed games in chronological order.
   * Defaults: initialElo = 1500, kFactor = 32, self-play excluded.
   */
  function computeEloHistory(games, options) {
    const opts = options && typeof options === 'object' ? options : {};
    const initialElo =
      typeof opts.initialElo === 'number' && Number.isFinite(opts.initialElo)
        ? opts.initialElo
        : DEFAULT_INITIAL_ELO;
    const kFactor =
      typeof opts.kFactor === 'number' && Number.isFinite(opts.kFactor) && opts.kFactor > 0
        ? opts.kFactor
        : DEFAULT_K_FACTOR;
    const includeSelfPlay = opts.includeSelfPlay === true;

    const ordered = sortGamesChronologically(games);
    const stateByModel = Object.create(null);
    const timeline = [];
    let step = 0;

    function ensureModel(name) {
      if (!Object.prototype.hasOwnProperty.call(stateByModel, name)) {
        stateByModel[name] = {
          model: name,
          rating: initialElo,
          initialElo: round1(initialElo),
          peakElo: round1(initialElo),
          minElo: round1(initialElo),
          games: 0,
          wins: 0,
          draws: 0,
          losses: 0,
          points: [
            {
              step: 0,
              gameId: null,
              elo: round1(initialElo),
              delta: 0,
              result: null,
              opponent: null,
              color: null,
              timestamp: null,
            },
          ],
        };
      }
      return stateByModel[name];
    }

    for (let i = 0; i < ordered.length; i += 1) {
      const game = ordered[i];
      if (isUnresolvedGame(game)) continue;
      const parsed = parseGameResult(game.result);
      if (!parsed) continue;
      const white = getWhiteModel(game);
      const black = getBlackModel(game);
      if (!white || !black) continue;
      if (!includeSelfPlay && white === black) continue;

      step += 1;
      const wState = ensureModel(white);
      const bState = ensureModel(black);

      const ratingWBefore = wState.rating;
      const ratingBBefore = bState.rating;

      const expW = expectedScore(ratingWBefore, ratingBBefore);
      const expB = 1 - expW;
      const deltaW = kFactor * (parsed.scoreWhite - expW);
      const deltaB = kFactor * (parsed.scoreBlack - expB);

      const gameId = extractNumericId(game);
      const timestamp = extractTimestampLabel(game);

      if (white === black) {
        // Self-play when explicitly enabled: update stats without net drift.
        wState.games += 1;
        if (parsed.winner === 'draw') wState.draws += 1;
        else {
          wState.wins += 1;
          wState.losses += 1;
        }
        wState.points.push({
          step,
          gameId,
          elo: round1(wState.rating),
          delta: 0,
          result: parsed.label,
          opponent: black,
          color: 'both',
          timestamp,
        });
        timeline.push({
          step,
          gameId,
          white,
          black,
          result: parsed.label,
          timestamp,
          whiteEloAfter: round1(wState.rating),
          blackEloAfter: round1(wState.rating),
          whiteDelta: 0,
          blackDelta: 0,
        });
        continue;
      }

      wState.rating = ratingWBefore + deltaW;
      bState.rating = ratingBBefore + deltaB;

      const wRounded = round1(wState.rating);
      const bRounded = round1(bState.rating);
      const wDeltaRounded = round1(deltaW);
      const bDeltaRounded = round1(deltaB);

      wState.games += 1;
      bState.games += 1;
      if (parsed.winner === 'white') {
        wState.wins += 1;
        bState.losses += 1;
      } else if (parsed.winner === 'black') {
        bState.wins += 1;
        wState.losses += 1;
      } else {
        wState.draws += 1;
        bState.draws += 1;
      }

      if (wRounded > wState.peakElo) wState.peakElo = wRounded;
      if (wRounded < wState.minElo) wState.minElo = wRounded;
      if (bRounded > bState.peakElo) bState.peakElo = bRounded;
      if (bRounded < bState.minElo) bState.minElo = bRounded;

      wState.points.push({
        step,
        gameId,
        elo: wRounded,
        delta: wDeltaRounded,
        result: parsed.label,
        opponent: black,
        color: 'white',
        timestamp,
      });
      bState.points.push({
        step,
        gameId,
        elo: bRounded,
        delta: bDeltaRounded,
        result: parsed.label,
        opponent: white,
        color: 'black',
        timestamp,
      });

      timeline.push({
        step,
        gameId,
        white,
        black,
        result: parsed.label,
        timestamp,
        whiteEloAfter: wRounded,
        blackEloAfter: bRounded,
        whiteDelta: wDeltaRounded,
        blackDelta: bDeltaRounded,
      });
    }

    const entries = Object.keys(stateByModel).map(function (name) {
      const s = stateByModel[name];
      const currentElo = round1(s.rating);
      const score = s.wins + 0.5 * s.draws;
      return {
        model: s.model,
        currentElo,
        initialElo: s.initialElo,
        peakElo: s.peakElo,
        minElo: s.minElo,
        delta: round1(currentElo - s.initialElo),
        games: s.games,
        wins: s.wins,
        draws: s.draws,
        losses: s.losses,
        scorePct: s.games > 0 ? round1((score / s.games) * 100) : 0,
        points: s.points,
      };
    });

    entries.sort(function (a, b) {
      if (b.currentElo !== a.currentElo) return b.currentElo - a.currentElo;
      if (b.games !== a.games) return b.games - a.games;
      return a.model.localeCompare(b.model);
    });

    const seriesByModel = Object.create(null);
    const ranking = [];
    const models = [];

    for (let i = 0; i < entries.length; i += 1) {
      const item = entries[i];
      models.push(item.model);
      seriesByModel[item.model] = item;
      ranking.push({
        rank: i + 1,
        model: item.model,
        elo: item.currentElo,
        delta: item.delta,
        games: item.games,
        wins: item.wins,
        draws: item.draws,
        losses: item.losses,
        scorePct: item.scorePct,
      });
    }

    return {
      initialElo: round1(initialElo),
      kFactor,
      totalGames: step,
      models,
      series: entries,
      seriesByModel,
      ranking,
      timeline,
    };
  }

  function makeEmptyColorSplit() {
    return { games: 0, wins: 0, draws: 0, losses: 0, scorePct: null };
  }

  function finalizeColorSplit(split) {
    if (split.games > 0) {
      split.scorePct = round1(((split.wins + 0.5 * split.draws) / split.games) * 100);
    } else {
      split.scorePct = null;
    }
    return split;
  }

  /**
   * Pure 1-vs-1 head-to-head comparator between two models over completed games.
   */
  function compareModelsHeadToHead(games, modelA, modelB, options) {
    const opts = options && typeof options === 'object' ? options : {};
    const nameA = cleanModelName(modelA);
    const nameB = cleanModelName(modelB);
    const recentLimit =
      typeof opts.recentLimit === 'number' && Number.isInteger(opts.recentLimit) && opts.recentLimit > 0
        ? opts.recentLimit
        : DEFAULT_RECENT_LIMIT;

    const history =
      opts.history && typeof opts.history === 'object' && opts.history.seriesByModel
        ? opts.history
        : computeEloHistory(games, opts);

    const seriesA = nameA && history.seriesByModel ? history.seriesByModel[nameA] || null : null;
    const seriesB = nameB && history.seriesByModel ? history.seriesByModel[nameB] || null : null;
    const eloA = seriesA ? seriesA.currentElo : null;
    const eloB = seriesB ? seriesB.currentElo : null;
    const eloDiff = eloA !== null && eloB !== null ? round1(eloA - eloB) : null;

    if (!nameA || !nameB || nameA === nameB) {
      return {
        valid: false,
        modelA: nameA || '',
        modelB: nameB || '',
        games: 0,
        winsA: 0,
        draws: 0,
        winsB: 0,
        scoreA: 0,
        scoreB: 0,
        scorePctA: null,
        scorePctB: null,
        asWhiteA: makeEmptyColorSplit(),
        asBlackA: makeEmptyColorSplit(),
        avgMoves: null,
        avgSeconds: null,
        eloA,
        eloB,
        eloDiff,
        eloDeltaA: 0,
        eloDeltaB: 0,
        recentGames: [],
      };
    }

    const ordered = sortGamesChronologically(games);
    let total = 0;
    let winsA = 0;
    let draws = 0;
    let winsB = 0;
    const asWhiteA = makeEmptyColorSplit();
    const asBlackA = makeEmptyColorSplit();
    let moveSum = 0;
    let moveSamples = 0;
    let secSum = 0;
    let secSamples = 0;
    const matched = [];

    for (let i = 0; i < ordered.length; i += 1) {
      const game = ordered[i];
      if (isUnresolvedGame(game)) continue;
      const parsed = parseGameResult(game.result);
      if (!parsed) continue;
      const white = getWhiteModel(game);
      const black = getBlackModel(game);
      if (!white || !black) continue;

      const aIsWhite = white === nameA && black === nameB;
      const aIsBlack = white === nameB && black === nameA;
      if (!aIsWhite && !aIsBlack) continue;

      total += 1;
      let outcomeForA = 'draw';
      if (aIsWhite) {
        asWhiteA.games += 1;
        if (parsed.winner === 'white') {
          winsA += 1;
          asWhiteA.wins += 1;
          outcomeForA = 'win';
        } else if (parsed.winner === 'black') {
          winsB += 1;
          asWhiteA.losses += 1;
          outcomeForA = 'loss';
        } else {
          draws += 1;
          asWhiteA.draws += 1;
        }
      } else {
        asBlackA.games += 1;
        if (parsed.winner === 'black') {
          winsA += 1;
          asBlackA.wins += 1;
          outcomeForA = 'win';
        } else if (parsed.winner === 'white') {
          winsB += 1;
          asBlackA.losses += 1;
          outcomeForA = 'loss';
        } else {
          draws += 1;
          asBlackA.draws += 1;
        }
      }

      const moves = extractMoveCount(game);
      if (moves !== null) {
        moveSum += moves;
        moveSamples += 1;
      }
      const avgSec = extractAvgSeconds(game);
      if (avgSec !== null) {
        secSum += avgSec;
        secSamples += 1;
      }

      matched.push({
        id: extractNumericId(game),
        timestamp: extractTimestampLabel(game),
        white,
        black,
        result: parsed.label,
        outcomeForA,
        moveCount: moves,
        avgSeconds: avgSec !== null ? round1(avgSec) : null,
        adjudicationStatus:
          typeof game.adjudication_status === 'string' && game.adjudication_status.trim()
            ? game.adjudication_status.trim()
            : null,
      });
    }

    // Sum Elo deltas exchanged directly between modelA and modelB in history timeline.
    let eloDeltaA = 0;
    let eloDeltaB = 0;
    if (history && Array.isArray(history.timeline)) {
      for (let i = 0; i < history.timeline.length; i += 1) {
        const entry = history.timeline[i];
        if (entry.white === nameA && entry.black === nameB) {
          eloDeltaA += entry.whiteDelta;
          eloDeltaB += entry.blackDelta;
        } else if (entry.white === nameB && entry.black === nameA) {
          eloDeltaA += entry.blackDelta;
          eloDeltaB += entry.whiteDelta;
        }
      }
    }

    const scoreA = round1(winsA + 0.5 * draws);
    const scoreB = round1(winsB + 0.5 * draws);

    return {
      valid: true,
      modelA: nameA,
      modelB: nameB,
      games: total,
      winsA,
      draws,
      winsB,
      scoreA,
      scoreB,
      scorePctA: total > 0 ? round1((scoreA / total) * 100) : null,
      scorePctB: total > 0 ? round1((scoreB / total) * 100) : null,
      asWhiteA: finalizeColorSplit(asWhiteA),
      asBlackA: finalizeColorSplit(asBlackA),
      avgMoves: moveSamples > 0 ? round1(moveSum / moveSamples) : null,
      avgSeconds: secSamples > 0 ? round1(secSum / secSamples) : null,
      eloA,
      eloB,
      eloDiff,
      eloDeltaA: round1(eloDeltaA),
      eloDeltaB: round1(eloDeltaB),
      recentGames: matched.slice(-recentLimit).reverse(),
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

  function truncateLabel(text, maxLen) {
    const str = String(text ?? '');
    if (str.length <= maxLen) return str;
    return str.slice(0, Math.max(1, maxLen - 1)) + '…';
  }

  function formatSigned(value) {
    if (typeof value !== 'number' || !Number.isFinite(value)) return '0.0';
    if (Math.abs(value) < 0.05) return '0.0';
    return (value > 0 ? '+' : '') + value.toFixed(1);
  }

  /**
   * Pure SVG generator for Elo history chart.
   * Strictly escapes all text/attributes and uses only hardcoded safe colors.
   */
  function buildEloHistorySvg(history, options) {
    const opts = options && typeof options === 'object' ? options : {};
    const safeHistory =
      history && typeof history === 'object' && Array.isArray(history.series)
        ? history
        : computeEloHistory([]);
    const maxSeries =
      typeof opts.maxSeries === 'number' && Number.isInteger(opts.maxSeries) && opts.maxSeries > 0
        ? Math.min(opts.maxSeries, 12)
        : DEFAULT_MAX_SERIES;
    const highlightSet = new Set(
      Array.isArray(opts.highlightModels)
        ? opts.highlightModels.map(cleanModelName).filter(Boolean)
        : []
    );

    const width = 640;
    const plotTop = 26;
    const plotBottom = 182;
    const padLeft = 56;
    const padRight = 20;
    const innerW = width - padLeft - padRight;
    const innerH = plotBottom - plotTop;
    const initialElo =
      typeof safeHistory.initialElo === 'number' && Number.isFinite(safeHistory.initialElo)
        ? safeHistory.initialElo
        : DEFAULT_INITIAL_ELO;

    // Pick top models plus any highlighted comparator models.
    const selected = [];
    const seen = new Set();
    for (let i = 0; i < safeHistory.series.length && selected.length < maxSeries; i += 1) {
      const s = safeHistory.series[i];
      if (!s || !s.model || seen.has(s.model)) continue;
      seen.add(s.model);
      selected.push(s);
    }
    if (highlightSet.size > 0 && safeHistory.seriesByModel) {
      for (const name of highlightSet) {
        if (!seen.has(name) && safeHistory.seriesByModel[name]) {
          seen.add(name);
          selected.push(safeHistory.seriesByModel[name]);
        }
      }
    }

    const legendCols = 2;
    const legendRows = selected.length > 0 ? Math.ceil(selected.length / legendCols) : 0;
    const legendStartY = plotBottom + 36;
    const legendRowH = 20;
    const height = legendRows > 0 ? legendStartY + legendRows * legendRowH + 10 : plotBottom + 36;

    if (selected.length === 0 || safeHistory.totalGames === 0) {
      const emptyAria = 'Wykres historii rankingu Elo. Brak zakończonych partii między różnymi modelami.';
      return (
        '<svg class="elo-chart__svg" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ' +
        width +
        ' ' +
        height +
        '" width="100%" preserveAspectRatio="xMidYMid meet" role="img" aria-label="' +
        escapeXml(emptyAria) +
        '">' +
        '<rect x="0" y="0" width="' + width + '" height="' + height + '" rx="10" style="fill:var(--s1)"/>' +
        '<line x1="' + padLeft + '" y1="' + plotTop + '" x2="' + padLeft + '" y2="' + plotBottom + '" stroke-width="1" style="stroke:var(--ac-ln)"/>' +
        '<line x1="' + padLeft + '" y1="' + plotBottom + '" x2="' + (width - padRight) + '" y2="' + plotBottom + '" stroke-width="1" style="stroke:var(--ac-ln)"/>' +
        '<line x1="' + padLeft + '" y1="' + round1(plotTop + innerH / 2) + '" x2="' + (width - padRight) + '" y2="' + round1(plotTop + innerH / 2) + '" stroke-width="1" stroke-dasharray="4 4" style="stroke:var(--ac-ln)"/>' +
        '<text x="' + (padLeft - 8) + '" y="' + round1(plotTop + innerH / 2 + 4) + '" text-anchor="end" font-size="11" font-family="Inter,system-ui,sans-serif" style="fill:var(--tx-2)">' + escapeXml(String(Math.round(initialElo))) + '</text>' +
        '<text x="' + padLeft + '" y="16" text-anchor="start" font-size="11" font-weight="700" font-family="Inter,system-ui,sans-serif" style="fill:var(--tx-2)">Elo</text>' +
        '<text x="' + round1(padLeft + innerW / 2) + '" y="' + (plotBottom + 24) + '" text-anchor="middle" font-size="11" font-family="Inter,system-ui,sans-serif" style="fill:var(--tx-2)">Kolejne partie</text>' +
        '<text x="' + round1(padLeft + innerW / 2) + '" y="' + round1(plotTop + innerH / 2 - 12) + '" text-anchor="middle" font-size="13" font-family="Inter,system-ui,sans-serif" style="fill:var(--tx)">Brak zakończonych partii między różnymi modelami.</text>' +
        '</svg>'
      );
    }

    let minVal = initialElo;
    let maxVal = initialElo;
    let maxStep = Math.max(1, safeHistory.totalGames || 1);

    for (let i = 0; i < selected.length; i += 1) {
      const pts = Array.isArray(selected[i].points) ? selected[i].points : [];
      for (let j = 0; j < pts.length; j += 1) {
        const val = pts[j].elo;
        if (typeof val === 'number' && Number.isFinite(val)) {
          if (val < minVal) minVal = val;
          if (val > maxVal) maxVal = val;
        }
        if (typeof pts[j].step === 'number' && pts[j].step > maxStep) {
          maxStep = pts[j].step;
        }
      }
    }

    const rawSpan = Math.max(40, maxVal - minVal);
    const padElo = Math.max(15, Math.ceil((rawSpan * 0.14) / 10) * 10);
    const yMin = Math.floor((minVal - padElo) / 10) * 10;
    const yMax = Math.ceil((maxVal + padElo) / 10) * 10;
    const ySpan = Math.max(20, yMax - yMin);

    const mapX = function (stepVal) {
      return round1(padLeft + (Math.max(0, Math.min(maxStep, stepVal)) / maxStep) * innerW);
    };
    const mapY = function (eloVal) {
      const ratio = (eloVal - yMin) / ySpan;
      return round1(plotBottom - ratio * innerH);
    };

    // Gridlines and Y ticks (4 intervals = 5 labels).
    let gridMarkup = '';
    const tickCount = 4;
    for (let t = 0; t <= tickCount; t += 1) {
      const eloTick = Math.round(yMin + (ySpan * t) / tickCount);
      const y = mapY(eloTick);
      gridMarkup +=
        '<line x1="' + padLeft + '" y1="' + y + '" x2="' + (width - padRight) + '" y2="' + y + '" stroke-width="1" style="stroke:var(--s3)"/>' +
        '<text x="' + (padLeft - 8) + '" y="' + round1(y + 4) + '" text-anchor="end" font-size="11" font-family="Inter,system-ui,sans-serif" style="fill:var(--tx-2)">' +
        escapeXml(String(eloTick)) +
        '</text>';
    }

    // Baseline at initialElo.
    const baseY = mapY(initialElo);
    if (baseY >= plotTop && baseY <= plotBottom) {
      gridMarkup +=
        '<line x1="' + padLeft + '" y1="' + baseY + '" x2="' + (width - padRight) + '" y2="' + baseY +
        '" stroke-width="1.2" stroke-dasharray="4 4" style="stroke:var(--ac-strong)"/>';
    }

    // Axes & X ticks.
    let axesMarkup =
      '<line x1="' + padLeft + '" y1="' + plotTop + '" x2="' + padLeft + '" y2="' + plotBottom + '" stroke-width="1.2" style="stroke:var(--ln-2)"/>' +
      '<line x1="' + padLeft + '" y1="' + plotBottom + '" x2="' + (width - padRight) + '" y2="' + plotBottom + '" stroke-width="1.2" style="stroke:var(--ln-2)"/>' +
      '<text x="' + padLeft + '" y="16" text-anchor="start" font-size="11" font-weight="700" font-family="Inter,system-ui,sans-serif" style="fill:var(--tx-2)">Elo (start ' + escapeXml(String(Math.round(initialElo))) + ')</text>' +
      '<text x="' + padLeft + '" y="' + (plotBottom + 16) + '" text-anchor="start" font-size="10" font-family="Inter,system-ui,sans-serif" style="fill:var(--tx-2)">Start</text>' +
      '<text x="' + (width - padRight) + '" y="' + (plotBottom + 16) + '" text-anchor="end" font-size="10" font-family="Inter,system-ui,sans-serif" style="fill:var(--tx-2)">#' + escapeXml(String(maxStep)) + '</text>' +
      '<text x="' + round1(padLeft + innerW / 2) + '" y="' + (plotBottom + 24) + '" text-anchor="middle" font-size="11" font-family="Inter,system-ui,sans-serif" style="fill:var(--tx-2)">Kolejne partie (chronologicznie)</text>';

    if (maxStep >= 4) {
      const midStep = Math.round(maxStep / 2);
      axesMarkup +=
        '<text x="' + mapX(midStep) + '" y="' + (plotBottom + 16) + '" text-anchor="middle" font-size="10" font-family="Inter,system-ui,sans-serif" style="fill:var(--tx-2)">#' +
        escapeXml(String(midStep)) +
        '</text>';
    }

    // Series polylines, markers, and legend.
    let linesMarkup = '';
    let markersMarkup = '';
    let legendMarkup = '<g class="elo-chart__legend" aria-label="Legenda modeli">';
    const colWidth = Math.floor((width - padLeft - padRight) / legendCols);

    for (let i = 0; i < selected.length; i += 1) {
      const series = selected[i];
      const color = SERIES_PALETTE[i % SERIES_PALETTE.length];
      const dash = SERIES_DASHES[i % SERIES_DASHES.length];
      const dashAttr = dash ? '" stroke-dasharray="' + dash : '';
      const isHighlighted = highlightSet.size > 0 && highlightSet.has(series.model);
      const isDimmed = highlightSet.size > 0 && !isHighlighted;
      const strokeW = isHighlighted ? '2.8' : '2';
      const opacity = isDimmed ? '0.45' : '1';
      const pts = Array.isArray(series.points) ? series.points : [];

      if (pts.length >= 2) {
        const polyPts = pts
          .map(function (pt) {
            return mapX(pt.step) + ',' + mapY(pt.elo);
          })
          .join(' ');
        linesMarkup +=
          '<polyline class="elo-chart__line" data-model="' +
          escapeXml(series.model) +
          '" fill="none" stroke="' +
          color +
          '" stroke-width="' +
          strokeW +
          dashAttr +
          '" stroke-linejoin="round" stroke-linecap="round" opacity="' +
          opacity +
          '" points="' +
          polyPts +
          '"/>';
      }

      for (let j = 0; j < pts.length; j += 1) {
        const pt = pts[j];
        const cx = mapX(pt.step);
        const cy = mapY(pt.elo);
        const radius = j === pts.length - 1 ? '3.8' : '2.6';
        const tip =
          series.model +
          ' · ' +
          (pt.step === 0 ? 'Start' : 'Partia #' + pt.step) +
          ': ' +
          pt.elo.toFixed(1) +
          ' Elo' +
          (pt.step > 0 ? ' (' + formatSigned(pt.delta) + ')' : '');
        markersMarkup +=
          '<circle class="elo-chart__point" cx="' +
          cx +
          '" cy="' +
          cy +
          '" r="' +
          radius +
          '" fill="' +
          color +
          '" stroke-width="1.2" opacity="' +
          opacity +
          '" style="stroke:var(--s1)"><title>' +
          escapeXml(tip) +
          '</title></circle>';
      }

      const row = Math.floor(i / legendCols);
      const col = i % legendCols;
      const lx = padLeft + col * colWidth;
      const ly = legendStartY + row * legendRowH;
      const legendText =
        truncateLabel(series.model, 24) +
        ' (' +
        series.currentElo.toFixed(1) +
        ', ' +
        formatSigned(series.delta) +
        ')';

      legendMarkup +=
        '<g class="elo-chart__legend-item">' +
        '<line class="elo-chart__legend-line" x1="' + lx + '" y1="' + (ly - 4) + '" x2="' + (lx + 26) + '" y2="' + (ly - 4) +
        '" stroke="' + color + dashAttr + '" stroke-width="2.6" stroke-linecap="round" opacity="' + opacity + '"/>' +
        '<text x="' + (lx + 32) + '" y="' + ly + '" font-size="11" font-family="Inter,system-ui,sans-serif" style="fill:var(--tx)">' +
        escapeXml(legendText) +
        '</text></g>';
    }
    legendMarkup += '</g>';

    const leader = selected[0];
    const ariaLabel =
      'Wykres historii rankingu Elo dla ' +
      selected.length +
      ' modeli po ' +
      safeHistory.totalGames +
      ' partiach. Lider: ' +
      leader.model +
      ' (' +
      leader.currentElo.toFixed(1) +
      ' Elo).';

    return (
      '<svg class="elo-chart__svg" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ' +
      width +
      ' ' +
      height +
      '" width="100%" preserveAspectRatio="xMidYMid meet" role="img" aria-label="' +
      escapeXml(ariaLabel) +
      '">' +
      '<rect x="0" y="0" width="' + width + '" height="' + height + '" rx="10" style="fill:var(--s1)"/>' +
      gridMarkup +
      axesMarkup +
      linesMarkup +
      markersMarkup +
      legendMarkup +
      '</svg>'
    );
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
    host.appendChild(createEl('p', 'notice', 'Podgląd wykresu Elo wymaga obsługi SVG w przeglądarce.'));
  }

  function collectAllModelNames(games, history) {
    const names = [];
    const seen = new Set();
    if (history && Array.isArray(history.models)) {
      for (const name of history.models) {
        if (name && !seen.has(name)) {
          seen.add(name);
          names.push(name);
        }
      }
    }
    if (Array.isArray(games)) {
      for (const game of games) {
        for (const candidate of [getWhiteModel(game), getBlackModel(game)]) {
          if (candidate && !seen.has(candidate)) {
            seen.add(candidate);
            names.push(candidate);
          }
        }
      }
    }
    return names;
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
    for (const model of models) {
      const opt = createEl('option', null, model);
      opt.value = model;
      selectEl.appendChild(opt);
    }
    const chosen = models.includes(preferredValue) ? preferredValue : models[0];
    selectEl.value = chosen;
    return chosen;
  }

  function makeMetricCard(label, value, toneClass) {
    const card = createEl('div', 'elo-h2h__metric' + (toneClass ? ' ' + toneClass : ''));
    card.appendChild(createEl('span', 'elo-h2h__metric-label', label));
    card.appendChild(createEl('strong', 'elo-h2h__metric-value', value));
    return card;
  }

  function renderH2HResult(host, stats) {
    if (!host || typeof document === 'undefined') return;
    clearChildren(host);

    if (!stats || !stats.modelA || !stats.modelB) {
      host.appendChild(
        createEl(
          'p',
          'elo-h2h__empty',
          'Wybierz dwa modele z listy powyżej, aby zobaczyć bezpośredni bilans 1-na-1.'
        )
      );
      return;
    }

    if (stats.modelA === stats.modelB) {
      host.appendChild(
        createEl(
          'p',
          'elo-h2h__empty',
          'Wybierz dwa różne modele — porównanie tego samego modelu ze sobą jest wyłączone z rankingu Elo.'
        )
      );
      return;
    }

    const header = createEl('div', 'elo-h2h__summary-header');
    header.appendChild(
      createEl('strong', 'elo-h2h__matchup', stats.modelA + ' vs ' + stats.modelB)
    );
    const eloBadgeText =
      stats.eloA !== null && stats.eloB !== null
        ? 'Elo: ' +
          stats.eloA.toFixed(1) +
          ' vs ' +
          stats.eloB.toFixed(1) +
          ' (' +
          formatSigned(stats.eloDiff) +
          ')'
        : 'Elo: brak danych';
    header.appendChild(createEl('span', 'elo-h2h__elo-badge', eloBadgeText));
    host.appendChild(header);

    if (stats.games === 0) {
      host.appendChild(
        createEl(
          'p',
          'elo-h2h__empty',
          'Brak bezpośrednich zakończonych partii między ' +
            stats.modelA +
            ' i ' +
            stats.modelB +
            '.'
        )
      );
      return;
    }

    const grid = createEl('div', 'elo-h2h__metrics');
    grid.appendChild(
      makeMetricCard(
        'Bilans A (W-R-P)',
        stats.winsA + '-' + stats.draws + '-' + stats.winsB,
        stats.winsA > stats.winsB ? 'elo-h2h__metric--pos' : stats.winsA < stats.winsB ? 'elo-h2h__metric--neg' : ''
      )
    );
    grid.appendChild(
      makeMetricCard(
        'Skuteczność A',
        stats.scorePctA !== null ? stats.scorePctA.toFixed(1) + '% (' + stats.scoreA + '/' + stats.games + ')' : '—'
      )
    );
    grid.appendChild(
      makeMetricCard(
        'A białymi',
        stats.asWhiteA.games > 0
          ? stats.asWhiteA.wins + '-' + stats.asWhiteA.draws + '-' + stats.asWhiteA.losses + ' (' + stats.asWhiteA.scorePct.toFixed(1) + '%)'
          : '0 partii'
      )
    );
    grid.appendChild(
      makeMetricCard(
        'A czarnymi',
        stats.asBlackA.games > 0
          ? stats.asBlackA.wins + '-' + stats.asBlackA.draws + '-' + stats.asBlackA.losses + ' (' + stats.asBlackA.scorePct.toFixed(1) + '%)'
          : '0 partii'
      )
    );
    grid.appendChild(
      makeMetricCard(
        'Śr. półruchów',
        stats.avgMoves !== null ? stats.avgMoves.toFixed(1) : '—'
      )
    );
    grid.appendChild(
      makeMetricCard(
        'Trend Elo (H2H)',
        formatSigned(stats.eloDeltaA) + ' / ' + formatSigned(stats.eloDeltaB),
        stats.eloDeltaA > 0 ? 'elo-h2h__metric--pos' : stats.eloDeltaA < 0 ? 'elo-h2h__metric--neg' : ''
      )
    );
    host.appendChild(grid);

    if (stats.recentGames.length > 0) {
      const recentWrap = createEl('div', 'elo-h2h__recent');
      recentWrap.appendChild(createEl('h4', 'elo-h2h__recent-title', 'Ostatnie bezpośrednie partie'));
      const list = createEl('ul', 'elo-h2h__recent-list');
      for (const game of stats.recentGames) {
        const li = createEl('li', 'elo-h2h__recent-item');
        const idText = game.id !== null ? '#' + game.id + ' · ' : '';
        const moveText = game.moveCount !== null ? ' · ' + game.moveCount + ' półruchów' : '';
        const dateText = game.timestamp ? ' · ' + game.timestamp.slice(0, 16).replace('T', ' ') : '';
        li.textContent =
          idText +
          game.white +
          ' vs ' +
          game.black +
          ' · wynik ' +
          game.result +
          moveText +
          dateText;
        list.appendChild(li);
      }
      recentWrap.appendChild(list);
      host.appendChild(recentWrap);
    }
  }

  function renderPanelUI() {
    if (typeof document === 'undefined') return null;
    const statusEl = document.getElementById('elo-history-status');
    const chartEl = document.getElementById('elo-history-chart');
    const selectA = document.getElementById('elo-compare-a');
    const selectB = document.getElementById('elo-compare-b');
    const resultEl = document.getElementById('elo-h2h-result');

    const history = currentHistory || computeEloHistory(currentGames);
    currentHistory = history;

    const allModels = collectAllModelNames(currentGames, history);
    const prevA = selectA ? selectA.value : '';
    const prevB = selectB ? selectB.value : '';

    const chosenA = populateSelect(selectA, allModels, prevA, 'Brak modeli');
    const defaultB =
      prevB && allModels.includes(prevB) && prevB !== chosenA
        ? prevB
        : allModels.find(function (m) { return m !== chosenA; }) || chosenA;
    const chosenB = populateSelect(selectB, allModels, defaultB, 'Brak modeli');

    const highlightModels = [chosenA, chosenB].filter(Boolean);
    if (chartEl) {
      const svg = buildEloHistorySvg(history, { highlightModels });
      renderSvgInto(chartEl, svg);
    }

    if (statusEl) {
      if (history.totalGames > 0) {
        const leader = history.ranking[0];
        statusEl.textContent =
          'Symulacja Elo (start ' +
          history.initialElo +
          ', K=' +
          history.kFactor +
          ') na podstawie ' +
          history.totalGames +
          ' zakończonych partii (' +
          history.models.length +
          ' modeli). Lider: ' +
          leader.model +
          ' (' +
          leader.elo.toFixed(1) +
          ' Elo).';
      } else {
        statusEl.textContent =
          'Brak zakończonych partii między różnymi modelami. Wykres i porównywarka zaktualizują się automatycznie po załadowaniu /api/games.';
      }
    }

    const stats = compareModelsHeadToHead(currentGames, chosenA, chosenB, { history });
    if (resultEl) {
      renderH2HResult(resultEl, stats);
    }
    return { history, stats };
  }

  function rerenderComparatorOnly() {
    if (typeof document === 'undefined') return null;
    const chartEl = document.getElementById('elo-history-chart');
    const selectA = document.getElementById('elo-compare-a');
    const selectB = document.getElementById('elo-compare-b');
    const resultEl = document.getElementById('elo-h2h-result');
    const history = currentHistory || computeEloHistory(currentGames);
    const modelA = selectA ? selectA.value : '';
    const modelB = selectB ? selectB.value : '';

    if (chartEl) {
      const svg = buildEloHistorySvg(history, { highlightModels: [modelA, modelB].filter(Boolean) });
      renderSvgInto(chartEl, svg);
    }
    const stats = compareModelsHeadToHead(currentGames, modelA, modelB, { history });
    if (resultEl) {
      renderH2HResult(resultEl, stats);
    }
    return stats;
  }

  function updateFromGames(games, options) {
    currentGames = Array.isArray(games) ? games.slice() : [];
    currentHistory = computeEloHistory(currentGames, options);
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
    window.fetch = function eloHistoryFetchWrapper(input, init) {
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

  function positionPanelAfterRankings() {
    if (typeof document === 'undefined') return;
    const viewHistory = document.getElementById('view-history');
    const panel = document.getElementById('elo-history-panel');
    if (viewHistory && panel && panel.parentNode === viewHistory) {
      viewHistory.appendChild(panel);
    }
  }

  function installHooks() {
    if (hooksInstalled || typeof document === 'undefined') return;
    hooksInstalled = true;

    positionPanelAfterRankings();
    installFetchObserver();

    const selectA = document.getElementById('elo-compare-a');
    const selectB = document.getElementById('elo-compare-b');
    const swapBtn = document.getElementById('elo-compare-swap');

    if (selectA) {
      selectA.addEventListener('change', rerenderComparatorOnly);
    }
    if (selectB) {
      selectB.addEventListener('change', rerenderComparatorOnly);
    }
    if (swapBtn) {
      swapBtn.addEventListener('click', function () {
        if (!selectA || !selectB) return;
        const tmp = selectA.value;
        selectA.value = selectB.value;
        selectB.value = tmp;
        rerenderComparatorOnly();
      });
    }

    renderPanelUI();
  }

  const api = {
    DEFAULT_INITIAL_ELO,
    DEFAULT_K_FACTOR,
    DEFAULT_MAX_SERIES,
    SERIES_PALETTE,
    parseGameResult,
    sortGamesChronologically,
    computeEloHistory,
    compareModelsHeadToHead,
    buildEloHistorySvg,
    updateFromGames,
    loadFromApi,
    installHooks,
  };

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  }
  if (root && typeof root === 'object') {
    root.ArenaEloHistory = api;
  }

  // Install fetch observer immediately so initial arena.js /api/games load is captured.
  installFetchObserver();

  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', installHooks, { once: true });
    } else {
      installHooks();
    }
  }
})(typeof window !== 'undefined' ? window : globalThis);
