/* Issue #683: Client-side game replay auto-play, speed selector (0.5x-4x) and move scrubber. */
(function (root) {
  'use strict';

  const START_FEN = 'rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1';
  const SPEED_OPTIONS = Object.freeze([0.5, 1, 2, 4]);
  const DEFAULT_SPEED = 1;
  const DEFAULT_BASE_MS = 1000;
  const PIECE_UNICODE = Object.freeze({
    K: '♔', Q: '♕', R: '♖', B: '♗', N: '♘', P: '♙',
    k: '♚', q: '♛', r: '♜', b: '♝', n: '♞', p: '♟',
  });
  const PIECE_NAMES = Object.freeze({
    k: 'Król', q: 'Hetman', r: 'Wieża', b: 'Goniec', n: 'Skoczek', p: 'Pionek',
  });
  const PGN_MOVE_NUM_RE = /^\d+\.(\.\.)?$/;
  const PGN_RESULT_TOKENS = new Set(['1-0', '0-1', '1/2-1/2', '*']);
  const UCI_RE = /^[a-h][1-8][a-h][1-8][qrbn]?$/;

  const activeMounts = new Map();
  let mountIdSeq = 0;

  function normalizeSpeed(speed) {
    const num = Number(speed);
    if (!Number.isFinite(num)) return null;
    return SPEED_OPTIONS.includes(num) ? num : null;
  }

  function intervalMsForSpeed(speed, baseMs) {
    const safeBase =
      typeof baseMs === 'number' && Number.isFinite(baseMs) && baseMs > 0
        ? baseMs
        : DEFAULT_BASE_MS;
    const safeSpeed = normalizeSpeed(speed);
    const divisor = safeSpeed !== null ? safeSpeed : DEFAULT_SPEED;
    return Math.max(1, Math.round(safeBase / divisor));
  }

  function formatSpeedLabel(speed) {
    return String(speed) + '×';
  }

  function parseBoardGrid(fen) {
    if (typeof fen !== 'string') return null;
    const trimmed = fen.trim();
    if (!trimmed) return null;
    const boardPart = trimmed.split(/\s+/)[0];
    if (!boardPart) return null;
    const ranks = boardPart.split('/');
    if (ranks.length !== 8) return null;
    const grid = [];
    for (let r = 0; r < 8; r += 1) {
      const row = [];
      const rank = ranks[r];
      if (!rank) return null;
      for (let i = 0; i < rank.length; i += 1) {
        const ch = rank[i];
        if (ch >= '1' && ch <= '8') {
          const count = ch.charCodeAt(0) - 48;
          for (let k = 0; k < count; k += 1) row.push('');
        } else if (Object.prototype.hasOwnProperty.call(PIECE_UNICODE, ch)) {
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

  function isValidFen(fen) {
    return parseBoardGrid(fen) !== null;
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
    if (typeof uci !== 'string' || !UCI_RE.test(uci)) return null;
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

  function pathIsClear(grid, r1, c1, r2, c2) {
    const dr = Math.sign(r2 - r1);
    const dc = Math.sign(c2 - c1);
    let r = r1 + dr;
    let c = c1 + dc;
    while (r !== r2 || c !== c2) {
      if (grid[r][c]) return false;
      r += dr;
      c += dc;
    }
    return true;
  }

  function canPieceReach(grid, pieceLower, isWhite, r1, c1, r2, c2, isCapture) {
    const dr = r2 - r1;
    const dc = c2 - c1;
    const adr = Math.abs(dr);
    const adc = Math.abs(dc);
    if (dr === 0 && dc === 0) return false;
    if (pieceLower === 'n') return (adr === 2 && adc === 1) || (adr === 1 && adc === 2);
    if (pieceLower === 'k') return adr <= 1 && adc <= 1;
    if (pieceLower === 'b') return adr === adc && pathIsClear(grid, r1, c1, r2, c2);
    if (pieceLower === 'r') return (dr === 0 || dc === 0) && pathIsClear(grid, r1, c1, r2, c2);
    if (pieceLower === 'q') return (adr === adc || dr === 0 || dc === 0) && pathIsClear(grid, r1, c1, r2, c2);
    if (pieceLower === 'p') {
      const dir = isWhite ? -1 : 1;
      const startRow = isWhite ? 6 : 1;
      if (isCapture) {
        return dr === dir && adc === 1;
      }
      if (dc !== 0 || grid[r2][c2]) return false;
      if (dr === dir) return true;
      if (r1 === startRow && dr === 2 * dir && !grid[r1 + dir][c1]) return true;
      return false;
    }
    return false;
  }

  function applySanToFen(fen, san) {
    if (typeof san !== 'string') return null;
    const cleaned = san.trim().replace(/[+#!?]+$/g, '');
    if (!cleaned) return null;
    const grid = parseBoardGrid(fen);
    if (!grid) return null;

    const parts = fen.trim().split(/\s+/);
    const side = parts[1] === 'b' ? 'b' : 'w';
    const isWhite = side === 'w';
    const nextSide = isWhite ? 'b' : 'w';

    if (cleaned === 'O-O' || cleaned === '0-0') {
      const row = isWhite ? 7 : 0;
      const king = isWhite ? 'K' : 'k';
      const rook = isWhite ? 'R' : 'r';
      if (grid[row][4] !== king) return null;
      grid[row][4] = '';
      grid[row][6] = king;
      if (grid[row][7] === rook) {
        grid[row][7] = '';
        grid[row][5] = rook;
      }
      return serializeBoardGrid(grid, nextSide);
    }
    if (cleaned === 'O-O-O' || cleaned === '0-0-0') {
      const row = isWhite ? 7 : 0;
      const king = isWhite ? 'K' : 'k';
      const rook = isWhite ? 'R' : 'r';
      if (grid[row][4] !== king) return null;
      grid[row][4] = '';
      grid[row][2] = king;
      if (grid[row][0] === rook) {
        grid[row][0] = '';
        grid[row][3] = rook;
      }
      return serializeBoardGrid(grid, nextSide);
    }

    const match = /^([KQRBN])?([a-h])?([1-8])?(x)?([a-h][1-8])(?:=([QRBN]))?$/.exec(cleaned);
    if (!match) return null;

    const pieceLetter = match[1] ? match[1].toLowerCase() : 'p';
    const disambigFile = match[2] ? match[2].charCodeAt(0) - 97 : null;
    const disambigRank = match[3] ? 8 - Number(match[3]) : null;
    const isCapture = Boolean(match[4]);
    const dest = match[5];
    const promo = match[6] ? match[6].toLowerCase() : '';

    const toCol = dest.charCodeAt(0) - 97;
    const toRow = 8 - Number(dest[1]);
    const expectedPiece = isWhite ? pieceLetter.toUpperCase() : pieceLetter;

    let chosen = null;
    for (let r = 0; r < 8; r += 1) {
      if (disambigRank !== null && r !== disambigRank) continue;
      for (let c = 0; c < 8; c += 1) {
        if (disambigFile !== null && c !== disambigFile) continue;
        if (grid[r][c] !== expectedPiece) continue;
        if (canPieceReach(grid, pieceLetter, isWhite, r, c, toRow, toCol, isCapture)) {
          chosen = { r, c };
          break;
        }
      }
      if (chosen) break;
    }

    if (!chosen) return null;
    if (pieceLetter === 'p' && isCapture && !grid[toRow][toCol]) {
      grid[chosen.r][toCol] = '';
    }
    grid[chosen.r][chosen.c] = '';
    grid[toRow][toCol] = promo ? (isWhite ? promo.toUpperCase() : promo) : expectedPiece;
    return serializeBoardGrid(grid, nextSide);
  }

  function parsePgnMoves(pgnText) {
    if (typeof pgnText !== 'string' || !pgnText.trim()) return [];
    const lines = pgnText.replace(/\r\n?/g, '\n').split('\n');
    const bodyLines = [];
    let inHeaders = true;
    for (let i = 0; i < lines.length; i += 1) {
      const line = lines[i];
      const stripped = line.trim();
      if (inHeaders) {
        if (/^\[[A-Za-z0-9_]+\s+"[^"]*"\]$/.test(stripped)) continue;
        if (!stripped) continue;
        inHeaders = false;
      }
      bodyLines.push(line);
    }
    let body = bodyLines.join(' ');
    body = body.replace(/\{[^}]*\}/g, ' ').replace(/;[^\n]*/g, ' ');
    let prev = '';
    while (body !== prev) {
      prev = body;
      body = body.replace(/\([^()]*\)/g, ' ');
    }
    const tokens = body.trim().split(/\s+/).filter(Boolean);
    const moves = [];
    for (let i = 0; i < tokens.length; i += 1) {
      const token = tokens[i];
      if (PGN_MOVE_NUM_RE.test(token) || PGN_RESULT_TOKENS.has(token)) continue;
      if (token.startsWith('$')) continue;
      const cleaned = token.replace(/^\d+\.+/, '').trim();
      if (cleaned) moves.push(cleaned);
    }
    return moves;
  }

  function extractMoveList(data) {
    if (!data || typeof data !== 'object') return [];
    const pgnSans = parsePgnMoves(data.pgn_with_metadata || data.pgn || '');
    let rawMoves = null;
    if (Array.isArray(data.moves) && data.moves.length > 0) {
      rawMoves = data.moves;
    } else if (Array.isArray(data.move_telemetry) && data.move_telemetry.length > 0) {
      rawMoves = data.move_telemetry;
    } else if (typeof data.inference_metadata_json === 'string' && data.inference_metadata_json.trim()) {
      try {
        const parsed = JSON.parse(data.inference_metadata_json);
        if (Array.isArray(parsed) && parsed.length > 0) rawMoves = parsed;
      } catch (_) {
        rawMoves = null;
      }
    }

    if (Array.isArray(rawMoves) && rawMoves.length > 0) {
      const items = [];
      const seenPlies = new Set();
      for (let i = 0; i < rawMoves.length; i += 1) {
        const m = rawMoves[i];
        if (!m || typeof m !== 'object') continue;
        const ply = typeof m.ply === 'number' && Number.isInteger(m.ply) && m.ply >= 1 ? m.ply : i + 1;
        const fallbackSan = ply - 1 >= 0 && ply - 1 < pgnSans.length ? pgnSans[ply - 1] : '';
        items.push({
          ply,
          san: typeof m.san === 'string' && m.san.trim() ? m.san.trim() : fallbackSan,
          uci: typeof m.uci === 'string' && m.uci.trim() ? m.uci.trim() : '',
          fen: typeof m.fen === 'string' ? m.fen : (typeof m.after_fen === 'string' ? m.after_fen : ''),
          color: typeof m.color === 'string' && m.color.trim() ? m.color.trim() : (ply % 2 === 1 ? 'white' : 'black'),
        });
        seenPlies.add(ply);
      }
      for (let i = 0; i < pgnSans.length; i += 1) {
        const ply = i + 1;
        if (seenPlies.has(ply)) continue;
        items.push({
          ply,
          san: pgnSans[i],
          uci: '',
          fen: '',
          color: ply % 2 === 1 ? 'white' : 'black',
        });
      }
      items.sort(function (a, b) { return a.ply - b.ply; });
      return items;
    }

    return pgnSans.map(function (san, idx) {
      return {
        ply: idx + 1,
        san,
        uci: '',
        fen: '',
        color: idx % 2 === 0 ? 'white' : 'black',
      };
    });
  }

  function buildReplayFrames(gameData) {
    const data = gameData && typeof gameData === 'object' ? gameData : {};
    const startFen = isValidFen(data.start_fen) ? data.start_fen.trim() : START_FEN;

    if (Array.isArray(data.fens) && data.fens.length > 0) {
      const frames = [];
      for (let i = 0; i < data.fens.length; i += 1) {
        const entry = data.fens[i];
        const isObj = entry !== null && typeof entry === 'object';
        const rawFen = isObj ? (entry.fen || entry.after_fen || '') : entry;
        const validFen = isValidFen(rawFen)
          ? rawFen.trim()
          : (frames.length > 0 ? frames[frames.length - 1].fen : startFen);
        frames.push({
          ply: isObj && typeof entry.ply === 'number' && Number.isInteger(entry.ply) ? entry.ply : i,
          fen: validFen,
          san: isObj && typeof entry.san === 'string' ? entry.san : '',
          uci: isObj && typeof entry.uci === 'string' ? entry.uci : '',
          color: isObj && typeof entry.color === 'string' ? entry.color : (i === 0 ? '' : (i % 2 === 1 ? 'white' : 'black')),
        });
      }
      if (frames.length > 0 && frames[0].ply > 0) {
        frames.unshift({ ply: 0, fen: startFen, san: '', uci: '', color: '' });
      }
      return { frames, totalPlies: Math.max(0, frames.length - 1), startFen };
    }

    const moves = extractMoveList(data);
    const frames = [{ ply: 0, fen: startFen, san: '', uci: '', color: '' }];
    let currentFen = startFen;

    for (let i = 0; i < moves.length; i += 1) {
      const move = moves[i];
      let nextFen = null;
      if (move.fen && isValidFen(move.fen)) {
        nextFen = move.fen.trim();
      } else if (move.uci && UCI_RE.test(move.uci)) {
        nextFen = applyUciToFen(currentFen, move.uci);
      } else if (move.san) {
        nextFen = applySanToFen(currentFen, move.san);
      }
      if (nextFen && isValidFen(nextFen)) {
        currentFen = nextFen;
      }
      frames.push({
        ply: i + 1,
        fen: currentFen,
        san: move.san || '',
        uci: move.uci || '',
        color: move.color || (i % 2 === 0 ? 'white' : 'black'),
      });
    }

    if (frames.length === 1) {
      const tailFen = isValidFen(data.final_fen)
        ? data.final_fen.trim()
        : (isValidFen(data.failure_fen) ? data.failure_fen.trim() : '');
      if (tailFen && tailFen.split(/\s+/)[0] !== startFen.split(/\s+/)[0]) {
        frames.push({ ply: 1, fen: tailFen, san: '', uci: '', color: 'white' });
      }
    }

    return { frames, totalPlies: Math.max(0, frames.length - 1), startFen };
  }

  function createReplayController(options) {
    const opts = options && typeof options === 'object' ? options : {};
    const totalPlies = Math.max(0, Math.floor(Number(opts.totalPlies) || 0));
    const safeBaseMs =
      typeof opts.baseMs === 'number' && Number.isFinite(opts.baseMs) && opts.baseMs > 0
        ? opts.baseMs
        : DEFAULT_BASE_MS;
    const onStep = typeof opts.onStep === 'function' ? opts.onStep : null;
    const onStateChange = typeof opts.onStateChange === 'function' ? opts.onStateChange : null;

    const scheduleInterval =
      typeof opts.setIntervalFn === 'function'
        ? opts.setIntervalFn
        : function (fn, ms) { return setInterval(fn, ms); };
    const cancelInterval =
      typeof opts.clearIntervalFn === 'function'
        ? opts.clearIntervalFn
        : function (id) { clearInterval(id); };

    const initPlyNum = Number(opts.initialPly);
    let ply = Number.isFinite(initPlyNum)
      ? Math.max(0, Math.min(totalPlies, Math.round(initPlyNum)))
      : 0;
    let speed = normalizeSpeed(opts.initialSpeed);
    if (speed === null) speed = DEFAULT_SPEED;
    let playing = false;
    let destroyed = false;
    let timerId = null;

    function getState() {
      return {
        ply,
        totalPlies,
        playing,
        speed,
        intervalMs: intervalMsForSpeed(speed, safeBaseMs),
        atStart: ply <= 0,
        atEnd: ply >= totalPlies,
        destroyed,
      };
    }

    function clearTimer() {
      if (timerId !== null) {
        cancelInterval(timerId);
        timerId = null;
      }
    }

    function emitStep() {
      if (onStep) onStep(ply, getState());
    }

    function emitState() {
      if (onStateChange) onStateChange(getState());
    }

    function tick() {
      if (destroyed || !playing) {
        clearTimer();
        return;
      }
      if (ply >= totalPlies) {
        clearTimer();
        playing = false;
        emitState();
        return;
      }
      ply += 1;
      if (ply >= totalPlies) {
        ply = totalPlies;
        clearTimer();
        playing = false;
        emitStep();
        emitState();
        return;
      }
      emitStep();
      emitState();
    }

    function startTimer() {
      clearTimer();
      timerId = scheduleInterval(tick, intervalMsForSpeed(speed, safeBaseMs));
    }

    function play() {
      if (destroyed) return getState();
      if (totalPlies <= 0) {
        playing = false;
        clearTimer();
        return getState();
      }
      if (playing) return getState();
      if (ply >= totalPlies) {
        ply = 0;
        emitStep();
      }
      playing = true;
      startTimer();
      emitState();
      return getState();
    }

    function pause() {
      const wasPlaying = playing;
      clearTimer();
      playing = false;
      if (wasPlaying) emitState();
      return getState();
    }

    function toggle() {
      return playing ? pause() : play();
    }

    function seek(targetPly) {
      if (destroyed) return getState();
      const num = Number(targetPly);
      if (!Number.isFinite(num)) return getState();
      const clamped = Math.max(0, Math.min(totalPlies, Math.round(num)));
      const prevPly = ply;
      const prevPlaying = playing;
      ply = clamped;
      if (playing && ply >= totalPlies) {
        clearTimer();
        playing = false;
      }
      if (ply !== prevPly) emitStep();
      if (ply !== prevPly || playing !== prevPlaying) emitState();
      return getState();
    }

    function next() {
      return seek(ply + 1);
    }

    function prev() {
      return seek(ply - 1);
    }

    function first() {
      return seek(0);
    }

    function last() {
      return seek(totalPlies);
    }

    function setSpeed(nextSpeed) {
      if (destroyed) return getState();
      const valid = normalizeSpeed(nextSpeed);
      if (valid === null || valid === speed) return getState();
      speed = valid;
      if (playing) startTimer();
      emitState();
      return getState();
    }

    function destroy() {
      const wasPlaying = playing;
      clearTimer();
      playing = false;
      destroyed = true;
      if (wasPlaying) emitState();
      return getState();
    }

    return {
      play,
      pause,
      toggle,
      seek,
      next,
      prev,
      first,
      last,
      setSpeed,
      destroy,
      getState,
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

  function formatMoveLabel(frame) {
    if (!frame || frame.ply <= 0) return 'Pozycja początkowa';
    const fullMove = Math.ceil(frame.ply / 2);
    const isBlack = frame.color === 'black' || (!frame.color && frame.ply % 2 === 0);
    const prefix = isBlack ? fullMove + '…' : fullMove + '.';
    if (frame.san && frame.uci) return 'Ruch ' + prefix + ' ' + frame.san + ' (' + frame.uci + ')';
    if (frame.san) return 'Ruch ' + prefix + ' ' + frame.san;
    if (frame.uci) return 'Ruch ' + prefix + ' ' + frame.uci;
    return 'Półruch #' + frame.ply;
  }

  function describeBoardAria(fen, ply, totalPlies) {
    const grid = parseBoardGrid(fen);
    if (!grid) return 'Mini-szachownica powtórki (' + ply + ' / ' + totalPlies + ')';
    const white = [];
    const black = [];
    for (let r = 0; r < 8; r += 1) {
      for (let c = 0; c < 8; c += 1) {
        const p = grid[r][c];
        if (!p) continue;
        const sq = String.fromCharCode(97 + c) + String(8 - r);
        const name = PIECE_NAMES[p.toLowerCase()] || p;
        if (p === p.toUpperCase()) white.push(name + ' ' + sq);
        else black.push(name + ' ' + sq);
      }
    }
    return (
      'Mini-szachownica powtórki (' + ply + ' / ' + totalPlies + '). ' +
      'Białe: ' + (white.length || 0) + ' bierek, czarne: ' + (black.length || 0) + ' bierek.'
    );
  }

  function renderMiniBoard(boardEl, frame, totalPlies) {
    if (!boardEl || typeof document === 'undefined') return;
    const fen = frame && isValidFen(frame.fen) ? frame.fen : START_FEN;
    const grid = parseBoardGrid(fen) || parseBoardGrid(START_FEN);
    const uci = frame && typeof frame.uci === 'string' && UCI_RE.test(frame.uci) ? frame.uci : '';
    const fromSq = uci ? uci.slice(0, 2) : '';
    const toSq = uci ? uci.slice(2, 4) : '';

    clearChildren(boardEl);
    boardEl.setAttribute('aria-label', describeBoardAria(fen, frame ? frame.ply : 0, totalPlies));

    for (let r = 0; r < 8; r += 1) {
      for (let c = 0; c < 8; c += 1) {
        const sqName = String.fromCharCode(97 + c) + String(8 - r);
        const piece = grid[r][c] || '';
        const isDark = (r + c) % 2 === 1;
        const cls = 'replay-player__sq ' + (isDark ? 'replay-player__sq--dark' : 'replay-player__sq--light');
        const cell = createEl('div', cls, piece ? (PIECE_UNICODE[piece] || '') : '');
        cell.setAttribute('aria-hidden', 'true');
        cell.setAttribute('data-sq', sqName);
        if (piece) {
          cell.setAttribute('data-piece-color', piece === piece.toUpperCase() ? 'white' : 'black');
        }
        if (sqName === fromSq) cell.setAttribute('data-replay-highlight', 'from');
        else if (sqName === toSq) cell.setAttribute('data-replay-highlight', 'to');
        boardEl.appendChild(cell);
      }
    }
  }

  function syncTelemetryHighlight(host, ply) {
    if (!host || typeof host.querySelectorAll !== 'function') return;
    const buttons = host.querySelectorAll('.move-telemetry-replay [data-telemetry-move]');
    const targetIdx = ply > 0 ? ply - 1 : -1;
    for (let i = 0; i < buttons.length; i += 1) {
      const btn = buttons[i];
      const idx = Number(btn.getAttribute('data-telemetry-move'));
      const active = targetIdx >= 0 && idx === targetIdx;
      if (btn.classList) {
        if (active) btn.classList.add('is-replay-active');
        else btn.classList.remove('is-replay-active');
      }
      if (active) btn.setAttribute('data-replay-current', 'true');
      else if (typeof btn.removeAttribute === 'function') btn.removeAttribute('data-replay-current');
    }
  }

  function destroyMount(host) {
    const mount = activeMounts.get(host);
    if (!mount) return false;
    activeMounts.delete(host);
    if (mount.observer && typeof mount.observer.disconnect === 'function') {
      try { mount.observer.disconnect(); } catch (_) {}
    }
    if (mount.controller && typeof mount.controller.destroy === 'function') {
      mount.controller.destroy();
    }
    return true;
  }

  function destroyAll() {
    const hosts = Array.from(activeMounts.keys());
    for (let i = 0; i < hosts.length; i += 1) {
      destroyMount(hosts[i]);
    }
  }

  function getController(host) {
    const mount = activeMounts.get(host);
    return mount ? mount.controller : null;
  }

  function mountReplayPlayer(host, gameData, options) {
    if (!host || typeof document === 'undefined') return null;
    destroyMount(host);

    const existing = host.querySelector ? host.querySelector('.replay-player') : null;
    if (existing && existing.parentNode && typeof existing.parentNode.removeChild === 'function') {
      existing.parentNode.removeChild(existing);
    }

    const opts = options && typeof options === 'object' ? options : {};
    const parsed = buildReplayFrames(gameData);
    const frames = parsed.frames;
    const totalPlies = parsed.totalPlies;
    const uid = ++mountIdSeq;

    const section = createEl('section', 'replay-player');
    section.setAttribute('aria-label', 'Odtwarzacz powtórki partii');
    section.setAttribute('data-replay-total', String(totalPlies));

    // Header row with title and ply / total counter
    const header = createEl('div', 'replay-player__header');
    const title = createEl('strong', 'replay-player__title', 'Odtwarzacz powtórki');
    const counter = createEl('span', 'replay-player__counter', '0 / ' + totalPlies);
    counter.setAttribute('data-replay-counter', 'true');
    header.appendChild(title);
    header.appendChild(counter);
    section.appendChild(header);

    // Stage: mini-board + move/FEN preview
    const stage = createEl('div', 'replay-player__stage');
    const boardEl = createEl('div', 'replay-player__board');
    boardEl.setAttribute('role', 'img');
    boardEl.setAttribute('data-replay-board', 'true');

    const meta = createEl('div', 'replay-player__meta');
    const moveLabel = createEl('p', 'replay-player__move', 'Pozycja początkowa');
    moveLabel.setAttribute('data-replay-move', 'true');
    const fenCaption = createEl('span', 'replay-player__fen-label', 'Pozycja FEN');
    const fenCode = createEl('code', 'replay-player__fen', frames[0].fen);
    fenCode.setAttribute('data-replay-fen', 'true');
    meta.appendChild(moveLabel);
    meta.appendChild(fenCaption);
    meta.appendChild(fenCode);

    stage.appendChild(boardEl);
    stage.appendChild(meta);
    section.appendChild(stage);

    // Scrubber row
    const scrubberRow = createEl('div', 'replay-player__scrubber-row');
    const scrubberId = 'replay-scrubber-' + uid;
    const scrubberLabel = createEl('label', 'replay-player__label', 'Półruch');
    scrubberLabel.setAttribute('for', scrubberId);
    const scrubber = createEl('input', 'replay-player__scrubber');
    scrubber.type = 'range';
    scrubber.id = scrubberId;
    scrubber.setAttribute('data-replay-scrubber', 'true');
    scrubber.setAttribute('min', '0');
    scrubber.setAttribute('max', String(totalPlies));
    scrubber.setAttribute('step', '1');
    scrubber.value = '0';
    scrubber.setAttribute('aria-label', 'Suwak półruchów');
    scrubber.disabled = totalPlies <= 0;
    scrubberRow.appendChild(scrubberLabel);
    scrubberRow.appendChild(scrubber);
    section.appendChild(scrubberRow);

    // Controls bar
    const controls = createEl('div', 'replay-player__controls');
    controls.setAttribute('role', 'group');
    controls.setAttribute('aria-label', 'Sterowanie odtwarzaniem powtórki');

    function makeButton(action, label, ariaLabel, extraClass) {
      const btn = createEl('button', 'secondary replay-player__btn' + (extraClass ? ' ' + extraClass : ''), label);
      btn.type = 'button';
      btn.setAttribute('data-replay-action', action);
      btn.setAttribute('aria-label', ariaLabel);
      return btn;
    }

    const btnFirst = makeButton('first', 'Start', 'Przejdź na początek partii');
    const btnPrev = makeButton('prev', 'Poprzedni', 'Poprzedni półruch');
    const btnToggle = createEl('button', 'replay-player__btn replay-player__btn--primary', 'Odtwarzaj');
    btnToggle.type = 'button';
    btnToggle.setAttribute('data-replay-action', 'toggle');
    btnToggle.setAttribute('aria-pressed', 'false');
    btnToggle.setAttribute('aria-label', 'Odtwarzaj powtórkę');
    const btnNext = makeButton('next', 'Następny', 'Następny półruch');
    const btnLast = makeButton('last', 'Koniec', 'Przejdź na koniec partii');

    const speedWrap = createEl('div', 'replay-player__speed-group');
    const speedId = 'replay-speed-' + uid;
    const speedLabel = createEl('label', 'replay-player__label', 'Prędkość');
    speedLabel.setAttribute('for', speedId);
    const speedSelect = createEl('select', 'replay-player__speed');
    speedSelect.id = speedId;
    speedSelect.setAttribute('data-replay-speed', 'true');
    speedSelect.setAttribute('aria-label', 'Prędkość odtwarzania');
    for (let i = 0; i < SPEED_OPTIONS.length; i += 1) {
      const sp = SPEED_OPTIONS[i];
      const opt = createEl('option', null, formatSpeedLabel(sp));
      opt.value = String(sp);
      if (sp === DEFAULT_SPEED) opt.selected = true;
      speedSelect.appendChild(opt);
    }
    speedSelect.value = String(DEFAULT_SPEED);
    speedWrap.appendChild(speedLabel);
    speedWrap.appendChild(speedSelect);

    controls.appendChild(btnFirst);
    controls.appendChild(btnPrev);
    controls.appendChild(btnToggle);
    controls.appendChild(btnNext);
    controls.appendChild(btnLast);
    controls.appendChild(speedWrap);
    section.appendChild(controls);

    function isDetachedOrHidden() {
      return Boolean(host.hidden) || section.parentNode !== host;
    }

    function renderFrame(ply, state) {
      if (isDetachedOrHidden()) {
        destroyMount(host);
        return;
      }
      const idx = Math.max(0, Math.min(frames.length - 1, ply));
      const frame = frames[idx] || frames[0];
      counter.textContent = idx + ' / ' + totalPlies;
      moveLabel.textContent = formatMoveLabel(frame);
      fenCode.textContent = frame.fen;
      scrubber.value = String(idx);
      scrubber.setAttribute('aria-valuenow', String(idx));
      scrubber.setAttribute('aria-valuetext', idx + ' z ' + totalPlies + ' półruchów');
      renderMiniBoard(boardEl, frame, totalPlies);
      syncTelemetryHighlight(host, idx);

      if (typeof CustomEvent === 'function' && typeof host.dispatchEvent === 'function') {
        try {
          host.dispatchEvent(new CustomEvent('arena:replay-step', {
            detail: { ply: idx, totalPlies, fen: frame.fen, move: frame, state },
          }));
        } catch (_) {}
      }
    }

    function syncControlState(state) {
      if (state.destroyed) return;
      if (isDetachedOrHidden()) {
        destroyMount(host);
        return;
      }
      btnFirst.disabled = state.atStart;
      btnPrev.disabled = state.atStart;
      btnNext.disabled = state.atEnd;
      btnLast.disabled = state.atEnd;
      btnToggle.disabled = state.totalPlies <= 0;
      btnToggle.textContent = state.playing ? 'Pauza' : 'Odtwarzaj';
      btnToggle.setAttribute('aria-pressed', state.playing ? 'true' : 'false');
      btnToggle.setAttribute('aria-label', state.playing ? 'Wstrzymaj powtórkę' : 'Odtwarzaj powtórkę');
      section.setAttribute('data-replay-playing', state.playing ? 'true' : 'false');
      section.setAttribute('data-replay-speed', String(state.speed));
      speedSelect.value = String(state.speed);
    }

    const controller = createReplayController({
      totalPlies,
      baseMs: opts.baseMs,
      initialPly: opts.initialPly,
      initialSpeed: opts.initialSpeed,
      setIntervalFn: opts.setIntervalFn,
      clearIntervalFn: opts.clearIntervalFn,
      onStep: renderFrame,
      onStateChange: syncControlState,
    });

    function addEvt(el, name, handler) {
      if (el && typeof el.addEventListener === 'function') {
        el.addEventListener(name, handler);
      } else if (el) {
        el['on' + name] = handler;
      }
    }

    addEvt(btnFirst, 'click', function () { controller.pause(); controller.first(); });
    addEvt(btnPrev, 'click', function () { controller.pause(); controller.prev(); });
    addEvt(btnToggle, 'click', function () { controller.toggle(); });
    addEvt(btnNext, 'click', function () { controller.pause(); controller.next(); });
    addEvt(btnLast, 'click', function () { controller.pause(); controller.last(); });

    const onScrub = function () {
      controller.seek(Number(scrubber.value));
    };
    addEvt(scrubber, 'input', onScrub);
    addEvt(scrubber, 'change', onScrub);

    addEvt(speedSelect, 'change', function () {
      controller.setSpeed(Number(speedSelect.value));
    });

    // Insert right after .game-export-header (or before other preview blocks)
    const headerNode = host.querySelector ? host.querySelector('.game-export-header') : null;
    if (headerNode && headerNode.parentNode === host && typeof host.insertBefore === 'function') {
      host.insertBefore(section, headerNode.nextSibling || null);
    } else {
      const anchor = host.querySelector
        ? (host.querySelector('.eval-replay-card') || host.querySelector('.move-telemetry-replay') || host.querySelector('.game-export-pgn'))
        : null;
      if (anchor && anchor.parentNode === host && typeof host.insertBefore === 'function') {
        host.insertBefore(section, anchor);
      } else if (typeof host.appendChild === 'function') {
        host.appendChild(section);
      }
    }

    // Hook close button in header if present so playback stops immediately on close.
    if (headerNode && typeof headerNode.querySelectorAll === 'function') {
      const headerBtns = headerNode.querySelectorAll('button');
      for (let i = 0; i < headerBtns.length; i += 1) {
        const b = headerBtns[i];
        if ((b.textContent || '').trim() === 'Zamknij') {
          if (typeof b.addEventListener === 'function') {
            b.addEventListener('click', function () { destroyMount(host); });
          } else if (typeof b.onclick === 'function') {
            const origOnClick = b.onclick;
            b.onclick = function () {
              destroyMount(host);
              return origOnClick.apply(this, arguments);
            };
          }
        }
      }
    }

    // Observe host mutations (hidden attribute or removal of player) to auto-stop.
    let observer = null;
    if (typeof MutationObserver === 'function') {
      try {
        observer = new MutationObserver(function () {
          if (isDetachedOrHidden()) destroyMount(host);
        });
        observer.observe(host, { childList: true, attributes: true, attributeFilter: ['hidden'] });
      } catch (_) {
        observer = null;
      }
    }

    activeMounts.set(host, { controller, section, observer, frames });

    const initialState = controller.getState();
    renderFrame(initialState.ply, initialState);
    syncControlState(initialState);

    return { controller, section, frames };
  }

  function installHooks() {
    if (typeof window === 'undefined' || typeof document === 'undefined') return;
    const original = window.renderGameExportPreview;
    if (typeof original !== 'function' || original.__arenaReplayPlayerWrapped) return;
    const wrapped = function wrappedRenderGameExportPreview(host, data) {
      destroyMount(host);
      const result = original.apply(this, arguments);
      try {
        mountReplayPlayer(host, data);
      } catch (_) {
        // Keep game export preview resilient even if replay player setup fails.
      }
      return result;
    };
    wrapped.__arenaReplayPlayerWrapped = true;
    window.renderGameExportPreview = wrapped;
  }

  const api = {
    START_FEN,
    SPEED_OPTIONS,
    DEFAULT_SPEED,
    DEFAULT_BASE_MS,
    intervalMsForSpeed,
    formatSpeedLabel,
    isValidFen,
    applyUciToFen,
    applySanToFen,
    parsePgnMoves,
    buildReplayFrames,
    createReplayController,
    mountReplayPlayer,
    getController,
    destroyMount,
    destroyAll,
    installHooks,
  };

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  }
  if (root && typeof root === 'object') {
    root.ArenaReplayPlayer = api;
  }
  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', installHooks, { once: true });
    } else {
      installHooks();
    }
  }
})(typeof window !== 'undefined' ? window : globalThis);
