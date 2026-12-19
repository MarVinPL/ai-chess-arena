/* Issue #654: Client-side Material Eval Bar and SVG advantage chart for live & replay views. */
(function (root) {
  'use strict';

  const START_FEN = 'rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1';
  const PIECE_VALUES = Object.freeze({ p: 1, n: 3, b: 3, r: 5, q: 9, k: 0 });
  const DEFAULT_BLUNDER_THRESHOLD = 3.0;
  const MIN_PCT = 5;
  const MAX_PCT = 95;
  const TANH_SCALE = 6;

  function round1(value) {
    return Math.round(value * 10) / 10;
  }

  function formatEvalLabel(balance) {
    if (!Number.isFinite(balance) || Math.abs(balance) < 0.05) return '0.0';
    return (balance > 0 ? '+' : '') + balance.toFixed(1);
  }

  function neutralEval(valid) {
    return {
      valid: Boolean(valid),
      white: 0,
      black: 0,
      balance: 0,
      whitePct: 50,
      blackPct: 50,
      winProbability: 0.5,
      label: '0.0',
      leader: 'even',
    };
  }

  /**
   * Pure helper: computes standard material balance (P=1, N=3, B=3, R=5, Q=9)
   * in pawns (positive = White advantage, negative = Black advantage) plus
   * smooth tanh-mapped fill percentage clamped to [5, 95].
   */
  function evaluateFenMaterial(fen) {
    if (typeof fen !== 'string') return neutralEval(false);
    const trimmed = fen.trim();
    if (!trimmed) return neutralEval(false);
    const boardPart = trimmed.split(/\s+/)[0];
    if (!boardPart) return neutralEval(false);
    const ranks = boardPart.split('/');
    if (ranks.length !== 8) return neutralEval(false);

    let white = 0;
    let black = 0;

    for (let r = 0; r < 8; r += 1) {
      const rank = ranks[r];
      if (!rank) return neutralEval(false);
      let files = 0;
      for (let i = 0; i < rank.length; i += 1) {
        const ch = rank[i];
        if (ch >= '1' && ch <= '8') {
          files += ch.charCodeAt(0) - 48;
        } else {
          const lower = ch.toLowerCase();
          if (!Object.prototype.hasOwnProperty.call(PIECE_VALUES, lower)) {
            return neutralEval(false);
          }
          const value = PIECE_VALUES[lower];
          if (ch === lower) black += value;
          else white += value;
          files += 1;
        }
      }
      if (files !== 8) return neutralEval(false);
    }

    const balance = round1(white - black);
    const rawPct = 50 + 45 * Math.tanh(balance / TANH_SCALE);
    const whitePct = round1(Math.min(MAX_PCT, Math.max(MIN_PCT, rawPct)));
    const blackPct = round1(100 - whitePct);
    const winProbability = Math.round((whitePct / 100) * 1000) / 1000;
    const leader = balance > 0 ? 'white' : balance < 0 ? 'black' : 'even';

    return {
      valid: true,
      white,
      black,
      balance,
      whitePct,
      blackPct,
      winProbability,
      label: formatEvalLabel(balance),
      leader,
    };
  }

  /**
   * Pure helper: computes per-ply material advantage and flags significant
   * material swings (>= 3.0 pawns delta by default) as turning points / blunders.
   */
  function computeAdvantageSeries(fens, options) {
    const opts = options && typeof options === 'object' ? options : {};
    const threshold =
      typeof opts.blunderThreshold === 'number' &&
      Number.isFinite(opts.blunderThreshold) &&
      opts.blunderThreshold > 0
        ? opts.blunderThreshold
        : DEFAULT_BLUNDER_THRESHOLD;

    if (!Array.isArray(fens) || fens.length === 0) {
      return {
        points: [],
        turningPoints: [],
        blunders: [],
        maxAbsBalance: 0,
        current: neutralEval(false),
        threshold,
      };
    }

    const points = [];
    const turningPoints = [];
    let maxAbsBalance = 0;
    let prevBalance = 0;
    let prevValid = false;

    for (let i = 0; i < fens.length; i += 1) {
      const entry = fens[i];
      const isObj = entry !== null && typeof entry === 'object';
      const fenStr = isObj ? entry.fen || entry.after_fen || '' : entry;
      const ev = evaluateFenMaterial(fenStr);
      const delta = i === 0 || !ev.valid || !prevValid ? 0 : round1(ev.balance - prevBalance);
      const absDelta = round1(Math.abs(delta));
      const isBlunder = i > 0 && ev.valid && prevValid && absDelta >= threshold;
      const swingDirection = delta > 0 ? 'white' : delta < 0 ? 'black' : 'even';

      const point = {
        index: i,
        ply: isObj && typeof entry.ply === 'number' ? entry.ply : i,
        fen: typeof fenStr === 'string' ? fenStr : '',
        valid: ev.valid,
        white: ev.white,
        black: ev.black,
        balance: ev.balance,
        whitePct: ev.whitePct,
        blackPct: ev.blackPct,
        winProbability: ev.winProbability,
        label: ev.label,
        leader: ev.leader,
        delta,
        absDelta,
        isBlunder,
        isTurningPoint: isBlunder,
        swingDirection,
        san: isObj && typeof entry.san === 'string' ? entry.san : '',
        uci: isObj && typeof entry.uci === 'string' ? entry.uci : '',
        color: isObj && typeof entry.color === 'string' ? entry.color : '',
      };

      points.push(point);
      if (isBlunder) turningPoints.push(point);
      if (ev.valid && Math.abs(ev.balance) > maxAbsBalance) {
        maxAbsBalance = Math.abs(ev.balance);
      }
      prevBalance = ev.balance;
      prevValid = ev.valid;
    }

    return {
      points,
      turningPoints,
      blunders: turningPoints,
      maxAbsBalance: round1(maxAbsBalance),
      current: points[points.length - 1],
      threshold,
    };
  }

  function parseBoardGrid(fen) {
    if (typeof fen !== 'string') return null;
    const boardPart = fen.trim().split(/\s+/)[0];
    if (!boardPart) return null;
    const ranks = boardPart.split('/');
    if (ranks.length !== 8) return null;
    const grid = [];
    for (let r = 0; r < 8; r += 1) {
      const row = [];
      for (let i = 0; i < ranks[r].length; i += 1) {
        const ch = ranks[r][i];
        if (ch >= '1' && ch <= '8') {
          const count = ch.charCodeAt(0) - 48;
          for (let k = 0; k < count; k += 1) row.push('');
        } else if (Object.prototype.hasOwnProperty.call(PIECE_VALUES, ch.toLowerCase())) {
          row.push(ch);
        } else {
          return null;
        }
      }
      if (row.length !== 8) return null;
      grid.push(row);
    }
    return grid;
  }

  function serializeBoardGrid(grid, sideToMove) {
    const ranks = [];
    for (let r = 0; r < 8; r += 1) {
      let empty = 0;
      let out = '';
      for (let c = 0; c < 8; c += 1) {
        const cell = grid[r][c];
        if (!cell) {
          empty += 1;
        } else {
          if (empty > 0) {
            out += String(empty);
            empty = 0;
          }
          out += cell;
        }
      }
      if (empty > 0) out += String(empty);
      ranks.push(out);
    }
    return ranks.join('/') + ' ' + (sideToMove === 'b' ? 'b' : 'w') + ' - - 0 1';
  }

  function applyUciToFen(fen, uci) {
    if (typeof uci !== 'string' || !/^[a-h][1-8][a-h][1-8][qrbn]?$/.test(uci)) return null;
    const grid = parseBoardGrid(fen);
    if (!grid) return null;

    const fromCol = uci.charCodeAt(0) - 97;
    const fromRow = 8 - Number(uci[1]);
    const toCol = uci.charCodeAt(2) - 97;
    const toRow = 8 - Number(uci[3]);
    const promo = uci.length === 5 ? uci[4] : '';

    const piece = grid[fromRow][fromCol];
    if (!piece) return null;

    const isWhite = piece === piece.toUpperCase();
    const lower = piece.toLowerCase();

    // En passant capture: diagonal pawn move onto an empty square.
    if (lower === 'p' && fromCol !== toCol && !grid[toRow][toCol]) {
      grid[fromRow][toCol] = '';
    }

    // Castling rook relocation.
    if (lower === 'k' && Math.abs(toCol - fromCol) === 2 && fromRow === toRow) {
      if (toCol === 6) {
        grid[toRow][5] = grid[toRow][7];
        grid[toRow][7] = '';
      } else if (toCol === 2) {
        grid[toRow][3] = grid[toRow][0];
        grid[toRow][0] = '';
      }
    }

    grid[fromRow][fromCol] = '';
    grid[toRow][toCol] = promo ? (isWhite ? promo.toUpperCase() : promo.toLowerCase()) : piece;

    const parts = fen.trim().split(/\s+/);
    const nextSide = parts[1] === 'b' ? 'w' : 'b';
    return serializeBoardGrid(grid, nextSide);
  }

  function reconstructFensFromMoves(moves, startFen) {
    const baseFen = typeof startFen === 'string' && evaluateFenMaterial(startFen).valid ? startFen : START_FEN;
    const list = Array.isArray(moves) ? moves : [];
    const result = [{ fen: baseFen, ply: 0, san: '', uci: '', color: '' }];
    let currentFen = baseFen;

    for (let i = 0; i < list.length; i += 1) {
      const move = list[i];
      if (!move || typeof move !== 'object') continue;
      const explicitFen = move.fen || move.after_fen;
      let nextFen = null;
      if (typeof explicitFen === 'string' && evaluateFenMaterial(explicitFen).valid) {
        nextFen = explicitFen;
      } else if (typeof move.uci === 'string') {
        nextFen = applyUciToFen(currentFen, move.uci);
      }
      if (!nextFen) continue;
      currentFen = nextFen;
      result.push({
        fen: nextFen,
        ply: typeof move.ply === 'number' ? move.ply : i + 1,
        san: typeof move.san === 'string' ? move.san : '',
        uci: typeof move.uci === 'string' ? move.uci : '',
        color: typeof move.color === 'string' ? move.color : (i % 2 === 0 ? 'white' : 'black'),
      });
    }

    return result;
  }

  function describeEvalText(ev) {
    if (!ev || !ev.valid) return 'Równowaga (0.0)';
    if (ev.leader === 'white') return 'Przewaga białych ' + ev.label;
    if (ev.leader === 'black') return 'Przewaga czarnych ' + ev.label;
    return 'Równowaga (0.0)';
  }

  function renderEvalBar(container, evalResult) {
    if (!container || typeof document === 'undefined') return;
    const ev = evalResult && typeof evalResult === 'object' ? evalResult : neutralEval(false);

    container.setAttribute('role', 'meter');
    container.setAttribute('aria-label', 'Przewaga materiałowa');
    container.setAttribute('aria-valuemin', '-39');
    container.setAttribute('aria-valuemax', '39');
    container.setAttribute('aria-valuenow', String(ev.balance));
    container.setAttribute('aria-valuetext', describeEvalText(ev));
    container.setAttribute('data-leader', ev.leader || 'even');

    let track = container.querySelector('.eval-bar__track');
    let whiteFill = container.querySelector('.eval-bar__fill--white');
    let score = container.querySelector('.eval-bar__score');

    if (!track || !whiteFill || !score) {
      container.innerHTML =
        '<div class="eval-bar__track">' +
        '<div class="eval-bar__fill eval-bar__fill--white"></div>' +
        '<div class="eval-bar__midline" aria-hidden="true"></div>' +
        '</div>' +
        '<span class="eval-bar__score" aria-hidden="true"></span>';
      whiteFill = container.querySelector('.eval-bar__fill--white');
      score = container.querySelector('.eval-bar__score');
    }

    whiteFill.style.height = ev.whitePct + '%';
    score.textContent = ev.label;
  }

  function escapeXml(text) {
    return String(text)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function buildAdvantageSvg(series) {
    const width = 320;
    const height = 84;
    const padX = 8;
    const padY = 8;
    const innerW = width - padX * 2;
    const innerH = height - padY * 2;
    const midY = padY + innerH / 2;
    const points = series && Array.isArray(series.points) ? series.points : [];
    const scale = Math.max(6, Math.min(18, (series && series.maxAbsBalance) || 6));

    const mapY = function (bal) {
      const clamped = Math.max(-scale, Math.min(scale, bal));
      return round1(midY - (clamped / scale) * (innerH / 2));
    };

    const coords = points.map(function (pt, idx) {
      const x =
        points.length <= 1
          ? round1(padX + innerW / 2)
          : round1(padX + (idx / (points.length - 1)) * innerW);
      const y = mapY(pt.balance);
      return { x, y, pt };
    });

    let lineMarkup = '';
    let areaMarkup = '';
    let markersMarkup = '';

    if (coords.length >= 2) {
      const clipId = 'eval-clip-' + (++svgClipCounter);
      const polyPts = coords.map(function (c) { return c.x + ',' + c.y; }).join(' ');
      const areaPts =
        coords[0].x + ',' + midY + ' ' + polyPts + ' ' + coords[coords.length - 1].x + ',' + midY;

      areaMarkup =
        '<clipPath id="' + clipId + '-w"><rect x="0" y="0" width="' + width + '" height="' + midY + '"/></clipPath>' +
        '<clipPath id="' + clipId + '-b"><rect x="0" y="' + midY + '" width="' + width + '" height="' + (height - midY) + '"/></clipPath>' +
        '<polygon points="' + areaPts + '" fill="rgba(232,244,240,0.22)" clip-path="url(#' + clipId + '-w)"/>' +
        '<polygon points="' + areaPts + '" fill="rgba(122,162,196,0.26)" clip-path="url(#' + clipId + '-b)"/>';

      lineMarkup =
        '<polyline fill="none" stroke-width="2" stroke-linejoin="round" stroke-linecap="round" points="' +
        polyPts +
        '" style="stroke:var(--ac)"/>';
    } else if (coords.length === 1) {
      lineMarkup =
        '<line x1="' + padX + '" y1="' + coords[0].y + '" x2="' + (width - padX) + '" y2="' + coords[0].y +
        '" stroke-width="1.5" stroke-dasharray="3 3" opacity="0.8" style="stroke:var(--ac)"/>';
    }

    for (let i = 0; i < coords.length; i += 1) {
      const item = coords[i];
      if (item.pt.isBlunder) {
        const moveText = item.pt.san ? ' (' + item.pt.san + ')' : '';
        const tip =
          'Zwrot w ruchu ' + item.pt.ply + moveText + ': ' + formatEvalLabel(item.pt.delta) +
          ' (bilans ' + item.pt.label + ')';
        markersMarkup +=
          '<circle class="eval-chart__blunder" cx="' + item.x + '" cy="' + item.y + '" r="3.6" stroke-width="1.2" style="fill:var(--dn-fg);stroke:var(--s1)">' +
          '<title>' + escapeXml(tip) + '</title></circle>';
      }
    }

    if (coords.length > 0) {
      const last = coords[coords.length - 1];
      markersMarkup +=
        '<circle class="eval-chart__current" cx="' + last.x + '" cy="' + last.y +
        '" r="3" stroke-width="1.2" style="fill:var(--tx);stroke:var(--s1)"/>';
    }

    const currentLabel = series && series.current ? series.current.label : '0.0';
    const blunderCount = series && Array.isArray(series.turningPoints) ? series.turningPoints.length : 0;
    const ariaLabel =
      'Wykres przewagi materiałowej. Aktualny bilans: ' + currentLabel +
      '. Liczba dużych zwrotów: ' + blunderCount + '.';

    return (
      '<svg class="eval-chart__svg" viewBox="0 0 ' + width + ' ' + height +
      '" role="img" aria-label="' + escapeXml(ariaLabel) + '">' +
      '<defs>' + areaMarkup.slice(0, areaMarkup.indexOf('<polygon') > -1 ? areaMarkup.indexOf('<polygon') : 0) + '</defs>' +
      '<rect x="0" y="0" width="' + width + '" height="' + height + '" rx="6" style="fill:var(--s1)"/>' +
      '<line x1="' + padX + '" y1="' + padY + '" x2="' + (width - padX) + '" y2="' + padY + '" stroke-width="1" stroke-dasharray="2 3" style="stroke:var(--ln)"/>' +
      '<line x1="' + padX + '" y1="' + midY + '" x2="' + (width - padX) + '" y2="' + midY + '" stroke-width="1" style="stroke:var(--ln-2)"/>' +
      '<line x1="' + padX + '" y1="' + (height - padY) + '" x2="' + (width - padX) + '" y2="' + (height - padY) + '" stroke-width="1" stroke-dasharray="2 3" style="stroke:var(--ln)"/>' +
      (areaMarkup.indexOf('<polygon') > -1 ? areaMarkup.slice(areaMarkup.indexOf('<polygon')) : '') +
      lineMarkup +
      markersMarkup +
      '</svg>'
    );
  }

  function renderAdvantageChart(container, series, options) {
    if (!container || typeof document === 'undefined') return;
    const opts = options && typeof options === 'object' ? options : {};
    const title = typeof opts.title === 'string' && opts.title ? opts.title : 'Przewaga materiałowa';
    const safeSeries =
      series && Array.isArray(series.points)
        ? series
        : computeAdvantageSeries([]);
    const current = safeSeries.current || neutralEval(false);
    const blunders = Array.isArray(safeSeries.turningPoints) ? safeSeries.turningPoints : [];
    const plies = Math.max(0, safeSeries.points.length - 1);

    let summaryText = '';
    if (blunders.length > 0) {
      const sample = blunders
        .slice(-3)
        .map(function (b) {
          return '#' + b.ply + (b.san ? ' ' + b.san : '') + ' (' + formatEvalLabel(b.delta) + ')';
        })
        .join(', ');
      summaryText = 'Zwroty (≥' + safeSeries.threshold + '): ' + blunders.length + ' · ' + sample;
    } else if (plies > 0) {
      summaryText = 'Ruchy: ' + plies + ' · brak dużych zwrotów (≥' + safeSeries.threshold + ')';
    } else {
      summaryText = 'Oczekiwanie na ruchy partii';
    }

    container.setAttribute('data-blunders', String(blunders.length));
    container.innerHTML =
      '<div class="eval-chart__header">' +
      '<strong class="eval-chart__title">' + escapeXml(title) + '</strong>' +
      '<span class="eval-chart__badge eval-chart__badge--' + escapeXml(current.leader || 'even') + '">' +
      escapeXml(current.label) +
      '</span>' +
      '</div>' +
      buildAdvantageSvg(safeSeries) +
      '<p class="eval-chart__meta">' + escapeXml(summaryText) + '</p>';
  }

  let liveFenHistory = [];
  let svgClipCounter = 0;

  function syncLiveBoard(fen, moves) {
    const validFen = typeof fen === 'string' && evaluateFenMaterial(fen).valid ? fen : START_FEN;
    const ev = evaluateFenMaterial(validFen);
    const barEl = typeof document !== 'undefined' ? document.getElementById('arena-eval-bar') : null;
    const chartEl = typeof document !== 'undefined' ? document.getElementById('arena-eval-chart') : null;

    let fenEntries = [];
    if (Array.isArray(moves) && moves.length > 0) {
      fenEntries = reconstructFensFromMoves(moves, START_FEN);
      const lastEntry = fenEntries[fenEntries.length - 1];
      if (!lastEntry || lastEntry.fen.split(' ')[0] !== validFen.split(' ')[0]) {
        fenEntries.push({ fen: validFen, ply: moves.length });
      }
      liveFenHistory = fenEntries.slice();
    } else {
      const lastHist = liveFenHistory[liveFenHistory.length - 1];
      if (!lastHist || validFen.split(' ')[0] === START_FEN.split(' ')[0]) {
        liveFenHistory = [{ fen: validFen, ply: 0 }];
      } else if (lastHist.fen.split(' ')[0] !== validFen.split(' ')[0]) {
        liveFenHistory.push({ fen: validFen, ply: liveFenHistory.length });
      }
      fenEntries = liveFenHistory;
    }

    const series = computeAdvantageSeries(fenEntries);
    if (barEl) renderEvalBar(barEl, ev);
    if (chartEl) renderAdvantageChart(chartEl, series, { title: 'Wykres przewagi materiałowej' });
    return { eval: ev, series };
  }

  function renderReplayEvalInto(host, data) {
    if (!host || !data || typeof document === 'undefined') return;
    let fens = [];
    if (Array.isArray(data.fens) && data.fens.length > 0) {
      fens = data.fens;
    } else if (Array.isArray(data.moves) && data.moves.length > 0) {
      fens = reconstructFensFromMoves(data.moves, data.start_fen || START_FEN);
    } else if (typeof data.final_fen === 'string' && evaluateFenMaterial(data.final_fen).valid) {
      fens = [data.start_fen || START_FEN, data.final_fen];
    } else {
      return;
    }

    const existing = host.querySelector('.eval-replay-card');
    if (existing) existing.remove();

    const series = computeAdvantageSeries(fens);
    const card = document.createElement('div');
    card.className = 'eval-replay-card';
    renderAdvantageChart(card, series, { title: 'Przewaga materiałowa (powtórka)' });

    const pre = host.querySelector('.game-export-pgn');
    if (pre && pre.parentNode === host) host.insertBefore(card, pre);
    else host.appendChild(card);
  }

  function update(payload) {
    const p = payload && typeof payload === 'object' ? payload : {};
    const barEl = typeof document !== 'undefined' ? document.getElementById('arena-eval-bar') : null;
    const chartEl = typeof document !== 'undefined' ? document.getElementById('arena-eval-chart') : null;

    let series;
    if (Array.isArray(p.fens) && p.fens.length > 0) {
      series = computeAdvantageSeries(p.fens, p.options);
    } else if (Array.isArray(p.moves) && p.moves.length > 0) {
      series = computeAdvantageSeries(reconstructFensFromMoves(p.moves, p.startFen || START_FEN), p.options);
    } else if (typeof p.fen === 'string') {
      series = computeAdvantageSeries([p.fen], p.options);
    } else {
      series = computeAdvantageSeries([START_FEN], p.options);
    }

    const ev = typeof p.fen === 'string' ? evaluateFenMaterial(p.fen) : series.current;
    if (barEl) renderEvalBar(barEl, ev);
    if (chartEl) renderAdvantageChart(chartEl, series, p.options);
    return { eval: ev, series };
  }

  function installHooks() {
    if (typeof window === 'undefined' || typeof document === 'undefined') return;

    if (typeof window.draw === 'function' && !window.draw.__arenaEvalBarWrapped) {
      const origDraw = window.draw;
      const wrappedDraw = function (fen, moves) {
        const result = origDraw.apply(this, arguments);
        try {
          syncLiveBoard(fen, moves);
        } catch (_) {
          // Never interrupt board rendering.
        }
        return result;
      };
      wrappedDraw.__arenaEvalBarWrapped = true;
      window.draw = wrappedDraw;
    }

    if (
      typeof window.renderGameExportPreview === 'function' &&
      !window.renderGameExportPreview.__arenaEvalBarWrapped
    ) {
      const origPreview = window.renderGameExportPreview;
      const wrappedPreview = function (host, data) {
        const result = origPreview.apply(this, arguments);
        try {
          renderReplayEvalInto(host, data);
        } catch (_) {
          // Never interrupt replay preview rendering.
        }
        return result;
      };
      wrappedPreview.__arenaEvalBarWrapped = true;
      window.renderGameExportPreview = wrappedPreview;
    }

    const initialFen = typeof window.lastBoardFen === 'string' && window.lastBoardFen ? window.lastBoardFen : START_FEN;
    const initialMoves = Array.isArray(window.lastBoardMoves) ? window.lastBoardMoves : [];
    syncLiveBoard(initialFen, initialMoves);
  }

  const api = {
    START_FEN,
    PIECE_VALUES,
    DEFAULT_BLUNDER_THRESHOLD,
    evaluateFenMaterial,
    computeAdvantageSeries,
    applyUciToFen,
    reconstructFensFromMoves,
    renderEvalBar,
    renderAdvantageChart,
    buildAdvantageSvg,
    update,
    syncLiveBoard,
    renderReplayEvalInto,
    installHooks,
  };

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  }
  if (root && typeof root === 'object') {
    root.ArenaEvalBar = api;
  }
  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', installHooks, { once: true });
    } else {
      installHooks();
    }
  }
})(typeof window !== 'undefined' ? window : globalThis);
