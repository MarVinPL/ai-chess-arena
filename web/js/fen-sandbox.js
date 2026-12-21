/* Issue #833: Client-side Interactive FEN/UCI position inspector and analysis sandbox. */
(function (root) {
  'use strict';

  const START_FEN = 'rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1';
  const PIECE_VALUES = Object.freeze({ p: 1, n: 3, b: 3, r: 5, q: 9, k: 0 });
  const PIECE_UNICODE = Object.freeze({
    K: '♔', Q: '♕', R: '♖', B: '♗', N: '♘', P: '♙',
    k: '♚', q: '♛', r: '♜', b: '♝', n: '♞', p: '♟',
  });
  const PIECE_NAMES_PL = Object.freeze({
    k: 'król', q: 'hetman', r: 'wieża', b: 'goniec', n: 'skoczek', p: 'pionek',
  });
  const VALID_PIECES = new Set(['P', 'N', 'B', 'R', 'Q', 'K', 'p', 'n', 'b', 'r', 'q', 'k']);
  const CASTLING_ORDER = Object.freeze(['K', 'Q', 'k', 'q']);
  const CASTLING_VALID = new Set(CASTLING_ORDER);
  const UCI_MOVE_RE = /^[a-h][1-8][a-h][1-8][qrbn]?$/i;
  const EP_SQUARE_RE = /^[a-h][36]$/;
  const NON_NEG_INT_RE = /^\d+$/;
  const CONTROL_CHAR_RE = /[\x00-\x1f\x7f]/;
  const TANH_SCALE = 6;
  const MIN_PCT = 5;
  const MAX_PCT = 95;

  const SANDBOX_PRESETS = Object.freeze([
    Object.freeze({
      id: 'start',
      name: 'Pozycja startowa',
      kind: 'fen',
      value: START_FEN,
      description: 'Klasyczne ustawienie początkowe.',
    }),
    Object.freeze({
      id: 'sicilian',
      name: 'Obrona Sycylijska',
      kind: 'uci',
      value: 'e2e4 c7c5 g1f3 b8c6 d2d4 c5d4 f3d4',
      description: 'Wariant otwarty Obrony sycylijskiej (ruch UCI).',
    }),
    Object.freeze({
      id: 'scholars-mate',
      name: 'Mat szewski',
      kind: 'fen',
      value: 'r1bqkb1r/pppp1Qpp/2n2n2/4p3/2B1P3/8/PPPP1PPP/RNB1K1NR b KQkq - 0 4',
      description: 'Pozycja po 1.e4 e5 2.Gc4 Sc6 3.Hh5 Sf6 4.Hxf7#.',
    }),
    Object.freeze({
      id: 'endgame',
      name: 'Końcówka królowo-pionowa',
      kind: 'fen',
      value: '8/5k2/8/4P3/4K3/8/8/8 w - - 0 42',
      description: 'Klasyczna końcówka król i pion przeciwko królowi.',
    }),
  ]);

  function round1(value) {
    return Math.round(value * 10) / 10;
  }

  function formatEvalLabel(balance) {
    if (!Number.isFinite(balance) || Math.abs(balance) < 0.05) return '0.0';
    return (balance > 0 ? '+' : '') + balance.toFixed(1);
  }

  function invalidFenResult(error) {
    return {
      valid: false,
      error,
      board: null,
      turn: null,
      castling: null,
      enPassant: null,
      halfmove: null,
      fullmove: null,
      pieceCounts: null,
    };
  }

  function createEmptyPieceCounts() {
    return {
      white: { K: 0, Q: 0, R: 0, B: 0, N: 0, P: 0, total: 0 },
      black: { k: 0, q: 0, r: 0, b: 0, n: 0, p: 0, total: 0 },
      total: 0,
    };
  }

  function normalizeCastlingString(raw) {
    if (typeof raw !== 'string' || !raw) return null;
    if (raw === '-') return '-';
    const seen = new Set();
    for (let i = 0; i < raw.length; i += 1) {
      const ch = raw[i];
      if (!CASTLING_VALID.has(ch) || seen.has(ch)) {
        return null;
      }
      seen.add(ch);
    }
    let out = '';
    for (let i = 0; i < CASTLING_ORDER.length; i += 1) {
      if (seen.has(CASTLING_ORDER[i])) out += CASTLING_ORDER[i];
    }
    return out || '-';
  }

  /**
   * Strict 6-field FEN parser and validator.
   * Returns { valid, error, board, turn, castling, enPassant, halfmove, fullmove, pieceCounts }.
   */
  function parseAndValidateFen(fen) {
    if (typeof fen !== 'string') {
      return invalidFenResult('FEN musi być niepustym ciągiem znaków.');
    }
    const trimmed = fen.trim();
    if (!trimmed) {
      return invalidFenResult('FEN nie może być pusty.');
    }
    if (CONTROL_CHAR_RE.test(trimmed)) {
      return invalidFenResult('FEN nie może zawierać znaków kontrolnych ani nowych linii.');
    }

    const parts = trimmed.split(/\s+/);
    if (parts.length !== 6) {
      return invalidFenResult(
        'FEN musi zawierać dokładnie 6 pól oddzielonych spacjami (otrzymano ' + parts.length + ').'
      );
    }

    const placement = parts[0];
    const turnPart = parts[1];
    const castlingPart = parts[2];
    const epPart = parts[3];
    const halfmovePart = parts[4];
    const fullmovePart = parts[5];

    const ranks = placement.split('/');
    if (ranks.length !== 8) {
      return invalidFenResult(
        'Układ figur FEN musi mieć dokładnie 8 rzędów (otrzymano ' + ranks.length + ').'
      );
    }

    const board = [];
    const pieceCounts = createEmptyPieceCounts();

    for (let r = 0; r < 8; r += 1) {
      const rankStr = ranks[r];
      const rankNum = 8 - r;
      if (!rankStr) {
        return invalidFenResult('Rząd ' + rankNum + ' w FEN jest pusty.');
      }

      const row = [];
      let prevWasDigit = false;
      for (let i = 0; i < rankStr.length; i += 1) {
        const ch = rankStr[i];
        if (ch >= '1' && ch <= '8') {
          if (prevWasDigit) {
            return invalidFenResult('Rząd ' + rankNum + ' zawiera sąsiadujące cyfry w FEN.');
          }
          const emptyCount = ch.charCodeAt(0) - 48;
          for (let k = 0; k < emptyCount; k += 1) {
            row.push('');
          }
          prevWasDigit = true;
        } else if (VALID_PIECES.has(ch)) {
          row.push(ch);
          if (ch === ch.toUpperCase()) {
            pieceCounts.white[ch] += 1;
            pieceCounts.white.total += 1;
          } else {
            pieceCounts.black[ch] += 1;
            pieceCounts.black.total += 1;
          }
          pieceCounts.total += 1;
          prevWasDigit = false;
        } else {
          return invalidFenResult('Nieznany znak w rzędzie ' + rankNum + ' układu figur FEN.');
        }
      }

      if (row.length !== 8) {
        return invalidFenResult(
          'Rząd ' + rankNum + ' ma nieprawidłową liczbę pól (' + row.length + ' zamiast 8).'
        );
      }
      board.push(row);
    }

    if (pieceCounts.white.K !== 1) {
      return invalidFenResult(
        'Pozycja musi zawierać dokładnie 1 białego króla (znaleziono ' + pieceCounts.white.K + ').'
      );
    }
    if (pieceCounts.black.k !== 1) {
      return invalidFenResult(
        'Pozycja musi zawierać dokładnie 1 czarnego króla (znaleziono ' + pieceCounts.black.k + ').'
      );
    }

    if (turnPart !== 'w' && turnPart !== 'b') {
      return invalidFenResult('Strona na posunięciu musi być równa „w” lub „b”.');
    }

    const normalizedCastling = normalizeCastlingString(castlingPart);
    if (normalizedCastling === null) {
      return invalidFenResult(
        'Nieprawidłowe prawa roszady (dozwolone „-” lub niepowtarzające się K, Q, k, q).'
      );
    }

    if (epPart !== '-' && !EP_SQUARE_RE.test(epPart)) {
      return invalidFenResult(
        'Nieprawidłowe pole bicia w przelocie (dozwolone „-” lub pole z linii 3/6, np. e3, c6).'
      );
    }

    if (!NON_NEG_INT_RE.test(halfmovePart)) {
      return invalidFenResult('Licznik półruchów (reguła 50 ruchów) musi być nieujemną liczbą całkowitą.');
    }
    const halfmove = Number(halfmovePart);
    if (!Number.isSafeInteger(halfmove) || halfmove < 0) {
      return invalidFenResult('Licznik półruchów (reguła 50 ruchów) musi być nieujemną liczbą całkowitą.');
    }

    if (!NON_NEG_INT_RE.test(fullmovePart)) {
      return invalidFenResult('Numer pełnego ruchu musi być liczbą całkowitą ≥ 1.');
    }
    const fullmove = Number(fullmovePart);
    if (!Number.isSafeInteger(fullmove) || fullmove < 1) {
      return invalidFenResult('Numer pełnego ruchu musi być liczbą całkowitą ≥ 1.');
    }

    return {
      valid: true,
      error: null,
      board,
      turn: turnPart,
      castling: normalizedCastling,
      enPassant: epPart,
      halfmove,
      fullmove,
      pieceCounts,
    };
  }

  /**
   * Rebuilds a canonical 6-field FEN string from a parsed FEN object.
   * Returns null if the parsed object is invalid.
   */
  function buildNormalizedFen(parsed) {
    if (!parsed || typeof parsed !== 'object' || parsed.valid === false) return null;
    if (!Array.isArray(parsed.board) || parsed.board.length !== 8) return null;

    const ranks = [];
    for (let r = 0; r < 8; r += 1) {
      const row = parsed.board[r];
      if (!Array.isArray(row) || row.length !== 8) return null;
      let empty = 0;
      let rankStr = '';
      for (let c = 0; c < 8; c += 1) {
        const cell = row[c];
        if (!cell) {
          empty += 1;
        } else if (typeof cell === 'string' && VALID_PIECES.has(cell)) {
          if (empty > 0) {
            rankStr += String(empty);
            empty = 0;
          }
          rankStr += cell;
        } else {
          return null;
        }
      }
      if (empty > 0) rankStr += String(empty);
      ranks.push(rankStr);
    }

    const turn = parsed.turn === 'b' ? 'b' : parsed.turn === 'w' ? 'w' : null;
    if (!turn) return null;

    const castling = normalizeCastlingString(
      typeof parsed.castling === 'string' ? parsed.castling : '-'
    );
    if (castling === null) return null;

    const ep = typeof parsed.enPassant === 'string' ? parsed.enPassant : '-';
    if (ep !== '-' && !EP_SQUARE_RE.test(ep)) return null;

    const halfmove = Number(parsed.halfmove);
    if (!Number.isSafeInteger(halfmove) || halfmove < 0) return null;

    const fullmove = Number(parsed.fullmove);
    if (!Number.isSafeInteger(fullmove) || fullmove < 1) return null;

    return [ranks.join('/'), turn, castling, ep, String(halfmove), String(fullmove)].join(' ');
  }

  function evaluateMaterialFallback(fen) {
    const parsed = parseAndValidateFen(fen);
    if (!parsed.valid) {
      return {
        valid: false,
        white: 0,
        black: 0,
        balance: 0,
        whitePct: 50,
        blackPct: 50,
        winProbability: 0.5,
        label: '0.0',
        leader: 'even',
        source: 'fallback',
      };
    }

    let white = 0;
    let black = 0;
    for (let r = 0; r < 8; r += 1) {
      for (let c = 0; c < 8; c += 1) {
        const ch = parsed.board[r][c];
        if (!ch) continue;
        const lower = ch.toLowerCase();
        const value = PIECE_VALUES[lower] || 0;
        if (ch === lower) black += value;
        else white += value;
      }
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
      source: 'fallback',
    };
  }

  function evaluateMaterial(fen, evalBar) {
    if (evalBar && typeof evalBar.evaluateFenMaterial === 'function') {
      const ev = evalBar.evaluateFenMaterial(fen);
      if (ev && typeof ev === 'object' && ev.valid) {
        return {
          valid: true,
          white: ev.white,
          black: ev.black,
          balance: ev.balance,
          whitePct: ev.whitePct,
          blackPct: ev.blackPct,
          winProbability: ev.winProbability,
          label: ev.label,
          leader: ev.leader,
          source: 'eval-bar',
        };
      }
    }
    return evaluateMaterialFallback(fen);
  }

  function updateCastlingRights(castling, fromSq, toSq) {
    if (!castling || castling === '-') return '-';
    const remaining = new Set(castling.split(''));
    if (fromSq === 'e1') {
      remaining.delete('K');
      remaining.delete('Q');
    } else if (fromSq === 'e8') {
      remaining.delete('k');
      remaining.delete('q');
    }
    if (fromSq === 'h1' || toSq === 'h1') remaining.delete('K');
    if (fromSq === 'a1' || toSq === 'a1') remaining.delete('Q');
    if (fromSq === 'h8' || toSq === 'h8') remaining.delete('k');
    if (fromSq === 'a8' || toSq === 'a8') remaining.delete('q');

    let out = '';
    for (let i = 0; i < CASTLING_ORDER.length; i += 1) {
      if (remaining.has(CASTLING_ORDER[i])) out += CASTLING_ORDER[i];
    }
    return out || '-';
  }

  function cloneBoard(board) {
    return board.map(function (row) { return row.slice(); });
  }

  function applyBoardMoveFallback(board, fromRow, fromCol, toRow, toCol, promo) {
    const next = cloneBoard(board);
    const piece = next[fromRow][fromCol];
    if (!piece) return null;

    const isWhite = piece === piece.toUpperCase();
    const lower = piece.toLowerCase();

    // En passant capture: diagonal pawn move onto an empty square.
    if (lower === 'p' && fromCol !== toCol && !next[toRow][toCol]) {
      next[fromRow][toCol] = '';
    }

    // Castling rook relocation.
    if (lower === 'k' && Math.abs(toCol - fromCol) === 2 && fromRow === toRow) {
      if (toCol === 6) {
        next[toRow][5] = next[toRow][7];
        next[toRow][7] = '';
      } else if (toCol === 2) {
        next[toRow][3] = next[toRow][0];
        next[toRow][0] = '';
      }
    }

    next[fromRow][fromCol] = '';
    next[toRow][toCol] = promo ? (isWhite ? promo.toUpperCase() : promo.toLowerCase()) : piece;
    return next;
  }

  function applySingleUciMove(currentFen, uci, evalBar) {
    if (typeof uci !== 'string' || !UCI_MOVE_RE.test(uci.trim())) {
      return { valid: false, error: 'Nieprawidłowy zapis ruchu UCI.' };
    }
    const clean = uci.trim().toLowerCase();
    const parsed = parseAndValidateFen(currentFen);
    if (!parsed.valid) {
      return { valid: false, error: parsed.error };
    }

    const fromCol = clean.charCodeAt(0) - 97;
    const fromRow = 8 - Number(clean[1]);
    const toCol = clean.charCodeAt(2) - 97;
    const toRow = 8 - Number(clean[3]);
    const promo = clean.length === 5 ? clean[4] : '';

    const piece = parsed.board[fromRow][fromCol];
    if (!piece) {
      return { valid: false, error: 'Brak bierki na polu startowym ruchu UCI: ' + clean + '.' };
    }

    const isWhitePiece = piece === piece.toUpperCase();
    if ((parsed.turn === 'w' && !isWhitePiece) || (parsed.turn === 'b' && isWhitePiece)) {
      return {
        valid: false,
        error: 'Ruch UCI ' + clean + ' nie należy do strony na posunięciu (' + parsed.turn + ').',
      };
    }

    const target = parsed.board[toRow][toCol];
    if (target) {
      const targetIsWhite = target === target.toUpperCase();
      if (targetIsWhite === isWhitePiece) {
        return {
          valid: false,
          error: 'Ruch UCI ' + clean + ' bije własną bierkę.',
        };
      }
    }

    const lower = piece.toLowerCase();
    if (promo && (lower !== 'p' || (toRow !== 0 && toRow !== 7))) {
      return {
        valid: false,
        error: 'Promocja w ruchu UCI ' + clean + ' jest możliwa tylko dla pionka na ostatniej linii.',
      };
    }

    const isEnPassantCapture = lower === 'p' && fromCol !== toCol && !target;
    const isCapture = Boolean(target) || isEnPassantCapture;
    const fromSq = clean.slice(0, 2);
    const toSq = clean.slice(2, 4);

    let nextPlacement = null;
    if (evalBar && typeof evalBar.applyUciToFen === 'function') {
      const evalNext = evalBar.applyUciToFen(currentFen, clean);
      if (typeof evalNext === 'string' && evalNext.trim()) {
        nextPlacement = evalNext.trim().split(/\s+/)[0];
      }
    }

    let nextBoard = null;
    if (!nextPlacement) {
      nextBoard = applyBoardMoveFallback(parsed.board, fromRow, fromCol, toRow, toCol, promo);
      if (!nextBoard) {
        return { valid: false, error: 'Nie udało się zastosować ruchu UCI: ' + clean + '.' };
      }
    }

    const nextTurn = parsed.turn === 'w' ? 'b' : 'w';
    const nextCastling = updateCastlingRights(parsed.castling, fromSq, toSq);

    let nextEp = '-';
    if (lower === 'p' && fromCol === toCol && Math.abs(toRow - fromRow) === 2) {
      const epRank = isWhitePiece ? '3' : '6';
      nextEp = clean[0] + epRank;
    }

    const nextHalfmove = lower === 'p' || isCapture ? 0 : parsed.halfmove + 1;
    const nextFullmove = parsed.turn === 'b' ? parsed.fullmove + 1 : parsed.fullmove;

    let candidateFen;
    if (nextPlacement) {
      candidateFen = [
        nextPlacement,
        nextTurn,
        nextCastling,
        nextEp,
        String(nextHalfmove),
        String(nextFullmove),
      ].join(' ');
    } else {
      candidateFen = buildNormalizedFen({
        valid: true,
        board: nextBoard,
        turn: nextTurn,
        castling: nextCastling,
        enPassant: nextEp,
        halfmove: nextHalfmove,
        fullmove: nextFullmove,
      });
    }

    const nextParsed = parseAndValidateFen(candidateFen);
    if (!nextParsed.valid) {
      return {
        valid: false,
        error: 'Po ruchu UCI ' + clean + ' powstała nieprawidłowa pozycja: ' + nextParsed.error,
      };
    }

    return {
      valid: true,
      fen: buildNormalizedFen(nextParsed),
      parsed: nextParsed,
    };
  }

  function tokenizeUciInput(input) {
    if (Array.isArray(input)) {
      const out = [];
      for (let i = 0; i < input.length; i += 1) {
        if (typeof input[i] !== 'string') return null;
        const tok = input[i].trim().toLowerCase();
        if (!tok) continue;
        if (!UCI_MOVE_RE.test(tok)) return null;
        out.push(tok);
      }
      return out.length > 0 ? out : null;
    }
    if (typeof input !== 'string') return null;
    const trimmed = input.trim();
    if (!trimmed) return null;
    const tokens = trimmed.split(/[\s,;]+/).filter(Boolean);
    if (tokens.length === 0) return null;
    const out = [];
    for (let i = 0; i < tokens.length; i += 1) {
      const tok = tokens[i].toLowerCase();
      if (!UCI_MOVE_RE.test(tok)) return null;
      out.push(tok);
    }
    return out;
  }

  function applyUciSequence(movesInput, options) {
    const opts = options && typeof options === 'object' ? options : {};
    const evalBar =
      opts.evalBar !== undefined
        ? opts.evalBar
        : (root && typeof root === 'object' && root.ArenaEvalBar ? root.ArenaEvalBar : null);
    const startFen =
      typeof opts.startFen === 'string' && parseAndValidateFen(opts.startFen).valid
        ? buildNormalizedFen(parseAndValidateFen(opts.startFen))
        : START_FEN;

    const moves = tokenizeUciInput(movesInput);
    if (!moves) {
      return {
        valid: false,
        error: 'Lista ruchów UCI zawiera nieprawidłowe tokeny (oczekiwano np. e2e4 c7c5).',
        fen: null,
        parsed: null,
        moves: [],
      };
    }

    let currentFen = startFen;
    let currentParsed = parseAndValidateFen(currentFen);

    for (let i = 0; i < moves.length; i += 1) {
      const step = applySingleUciMove(currentFen, moves[i], evalBar);
      if (!step.valid) {
        return {
          valid: false,
          error: 'Błąd w ruchu #' + (i + 1) + ' (' + moves[i] + '): ' + step.error,
          fen: null,
          parsed: null,
          moves: moves.slice(0, i),
        };
      }
      currentFen = step.fen;
      currentParsed = step.parsed;
    }

    return {
      valid: true,
      error: null,
      fen: currentFen,
      parsed: currentParsed,
      moves,
    };
  }

  function formatCastlingPl(castling) {
    if (!castling || castling === '-') return 'Brak (-)';
    const white = [];
    const black = [];
    if (castling.indexOf('K') !== -1) white.push('O-O');
    if (castling.indexOf('Q') !== -1) white.push('O-O-O');
    if (castling.indexOf('k') !== -1) black.push('O-O');
    if (castling.indexOf('q') !== -1) black.push('O-O-O');
    const parts = [];
    if (white.length) parts.push('Białe ' + white.join(', '));
    if (black.length) parts.push('Czarne ' + black.join(', '));
    return castling + ' (' + parts.join(' · ') + ')';
  }

  function formatMaterialLeaderPl(material) {
    if (!material || !material.valid) return '—';
    if (material.leader === 'white') return material.label + ' (przewaga białych)';
    if (material.leader === 'black') return material.label + ' (przewaga czarnych)';
    return '0.0 (równowaga)';
  }

  function emptyInspectError(inputType, error) {
    return {
      valid: false,
      error,
      inputType,
      normalizedFen: null,
      parsed: null,
      turn: null,
      turnLabel: '—',
      castling: null,
      castlingLabel: '—',
      enPassant: null,
      halfmove: null,
      fullmove: null,
      pieceCounts: null,
      moves: [],
      plies: 0,
      material: null,
      opening: null,
    };
  }

  /**
   * Auto-detects whether input is a FEN string or a UCI move sequence,
   * validates and normalizes it, evaluates material (via ArenaEvalBar or fallback),
   * and classifies ECO opening (via ArenaEcoOpenings for UCI sequences).
   */
  function inspectPosition(input, options) {
    const opts = options && typeof options === 'object' ? options : {};
    const evalBar =
      opts.evalBar !== undefined
        ? opts.evalBar
        : (root && typeof root === 'object' && root.ArenaEvalBar ? root.ArenaEvalBar : null);
    const ecoOpenings =
      opts.ecoOpenings !== undefined
        ? opts.ecoOpenings
        : (root && typeof root === 'object' && root.ArenaEcoOpenings ? root.ArenaEcoOpenings : null);

    if (Array.isArray(input)) {
      if (input.length === 0) {
        return emptyInspectError('empty', 'Wprowadź pozycję FEN lub sekwencję ruchów UCI.');
      }
      const seq = applyUciSequence(input, { evalBar, startFen: opts.startFen });
      if (!seq.valid) {
        return emptyInspectError('uci', seq.error);
      }
      const material = evaluateMaterial(seq.fen, evalBar);
      const opening =
        ecoOpenings && typeof ecoOpenings.classifyOpening === 'function'
          ? ecoOpenings.classifyOpening(seq.moves)
          : null;
      return buildInspectSuccess('uci', seq.fen, seq.parsed, seq.moves, material, opening);
    }

    if (typeof input !== 'string') {
      return emptyInspectError('empty', 'Wprowadź pozycję FEN lub sekwencję ruchów UCI.');
    }

    const trimmed = input.trim();
    if (!trimmed) {
      return emptyInspectError('empty', 'Wprowadź pozycję FEN lub sekwencję ruchów UCI.');
    }

    // FEN detection: contains rank separator '/'
    if (trimmed.indexOf('/') !== -1) {
      const parsed = parseAndValidateFen(trimmed);
      if (!parsed.valid) {
        return emptyInspectError('fen', parsed.error);
      }
      const normalizedFen = buildNormalizedFen(parsed);
      const material = evaluateMaterial(normalizedFen, evalBar);
      return buildInspectSuccess('fen', normalizedFen, parsed, [], material, null);
    }

    // UCI detection: all tokens match UCI coordinate notation
    const uciTokens = tokenizeUciInput(trimmed);
    if (uciTokens) {
      const seq = applyUciSequence(uciTokens, { evalBar, startFen: opts.startFen });
      if (!seq.valid) {
        return emptyInspectError('uci', seq.error);
      }
      const material = evaluateMaterial(seq.fen, evalBar);
      const opening =
        ecoOpenings && typeof ecoOpenings.classifyOpening === 'function'
          ? ecoOpenings.classifyOpening(seq.moves)
          : null;
      return buildInspectSuccess('uci', seq.fen, seq.parsed, seq.moves, material, opening);
    }

    return emptyInspectError(
      'unknown',
      'Nie rozpoznano poprawnego FEN (6 pól, 8 rzędów oddzielonych „/”) ani sekwencji ruchów UCI (np. e2e4 c7c5).'
    );
  }

  function buildInspectSuccess(inputType, normalizedFen, parsed, moves, material, opening) {
    return {
      valid: true,
      error: null,
      inputType,
      normalizedFen,
      parsed,
      turn: parsed.turn,
      turnLabel: parsed.turn === 'w' ? 'Białe (w)' : 'Czarne (b)',
      castling: parsed.castling,
      castlingLabel: formatCastlingPl(parsed.castling),
      enPassant: parsed.enPassant,
      halfmove: parsed.halfmove,
      fullmove: parsed.fullmove,
      pieceCounts: parsed.pieceCounts,
      moves: moves.slice(),
      plies: moves.length,
      material,
      opening: opening || null,
    };
  }

  // --- Safe DOM rendering (strictly createElement + textContent, zero raw HTML sinks) ---

  function clearNode(node) {
    if (!node) return;
    if (typeof node.replaceChildren === 'function') {
      node.replaceChildren();
    } else {
      node.textContent = '';
    }
  }

  function createEl(doc, tag, className, text) {
    const el = doc.createElement(tag);
    if (className) el.className = className;
    if (text !== undefined && text !== null) el.textContent = String(text);
    return el;
  }

  function buildBoardAriaLabel(parsed) {
    if (!parsed || !parsed.valid || !Array.isArray(parsed.board)) {
      return 'Podgląd szachownicy inspektora FEN: brak poprawnej pozycji.';
    }
    const white = [];
    const black = [];
    for (let r = 0; r < 8; r += 1) {
      const rank = 8 - r;
      for (let c = 0; c < 8; c += 1) {
        const piece = parsed.board[r][c];
        if (!piece) continue;
        const file = String.fromCharCode(97 + c);
        const sq = file + rank;
        const name = PIECE_NAMES_PL[piece.toLowerCase()] || 'bierka';
        if (piece === piece.toUpperCase()) white.push(name + ' ' + sq);
        else black.push(name + ' ' + sq);
      }
    }
    return (
      'Podgląd szachownicy inspektora FEN. Białe: ' +
      (white.length ? white.join(', ') : 'brak bierek') +
      '. Czarne: ' +
      (black.length ? black.join(', ') : 'brak bierek') +
      '.'
    );
  }

  function renderBoard(boardEl, parsed, docRef) {
    if (!boardEl) return false;
    const doc = docRef || boardEl.ownerDocument || (typeof document !== 'undefined' ? document : null);
    if (!doc) return false;

    clearNode(boardEl);
    const isValid = Boolean(parsed && parsed.valid && Array.isArray(parsed.board));
    boardEl.setAttribute('data-valid', isValid ? 'true' : 'false');
    boardEl.setAttribute('role', 'img');
    boardEl.setAttribute('aria-label', buildBoardAriaLabel(parsed));

    for (let r = 0; r < 8; r += 1) {
      const rank = 8 - r;
      for (let c = 0; c < 8; c += 1) {
        const file = String.fromCharCode(97 + c);
        const sqName = file + rank;
        const sqColor = (r + c) % 2 === 1 ? 'dark' : 'light';
        const piece = isValid ? parsed.board[r][c] : '';
        const pieceColor = !piece ? 'empty' : piece === piece.toUpperCase() ? 'white' : 'black';

        const sq = createEl(doc, 'div', 'fen-sandbox__sq fen-sandbox__sq--' + sqColor);
        sq.setAttribute('data-square', sqName);
        sq.setAttribute('data-file', file);
        sq.setAttribute('data-rank', String(rank));
        sq.setAttribute('data-piece-color', pieceColor);

        if (piece && Object.prototype.hasOwnProperty.call(PIECE_UNICODE, piece)) {
          const pieceSpan = createEl(doc, 'span', 'fen-sandbox__piece', PIECE_UNICODE[piece]);
          pieceSpan.setAttribute('aria-hidden', 'true');
          sq.appendChild(pieceSpan);
        }
        boardEl.appendChild(sq);
      }
    }
    return isValid;
  }

  function renderReport(metaEl, report, docRef) {
    if (!metaEl) return false;
    const doc = docRef || metaEl.ownerDocument || (typeof document !== 'undefined' ? document : null);
    if (!doc) return false;

    clearNode(metaEl);

    if (!report || !report.valid) {
      const errBox = createEl(doc, 'div', 'fen-sandbox__error-box');
      errBox.setAttribute('role', 'alert');
      errBox.appendChild(
        createEl(doc, 'strong', 'fen-sandbox__error-title', 'Nieprawidłowe dane wejściowe')
      );
      errBox.appendChild(
        createEl(
          doc,
          'p',
          'fen-sandbox__error-text',
          report && report.error ? report.error : 'Wprowadź poprawny FEN lub ruchy UCI.'
        )
      );
      metaEl.appendChild(errBox);
      return false;
    }

    const fenBox = createEl(doc, 'div', 'fen-sandbox__fen-box');
    fenBox.appendChild(createEl(doc, 'span', 'fen-sandbox__fen-label', 'Znormalizowany FEN'));
    fenBox.appendChild(createEl(doc, 'code', 'fen-sandbox__fen-code', report.normalizedFen));
    metaEl.appendChild(fenBox);

    const dl = createEl(doc, 'dl', 'fen-sandbox__dl');
    const modeText =
      report.inputType === 'uci'
        ? 'Ruchy UCI (' + report.plies + ' półruchów)'
        : 'Pozycja FEN';

    const materialText = report.material
      ? formatMaterialLeaderPl(report.material) +
        ' · Białe ' + report.material.white +
        ' / Czarne ' + report.material.black
      : '—';

    let openingText = 'Klasyfikacja ECO dostępna dla sekwencji ruchów UCI';
    if (report.opening) {
      openingText =
        report.opening.eco + ' · ' + report.opening.name +
        ' (' + report.opening.plName + ', ' + report.opening.matchedPlies + ' półruchów)';
    } else if (report.inputType === 'uci') {
      openingText = 'Nierozpoznany debiut (poza bazą ECO A00–E99)';
    }

    const pieceSummary =
      report.pieceCounts
        ? 'Białe: ' + report.pieceCounts.white.total +
          ' · Czarne: ' + report.pieceCounts.black.total +
          ' (łącznie ' + report.pieceCounts.total + ')'
        : '—';

    const rows = [
      ['Tryb analizy', modeText],
      ['Na posunięciu', report.turnLabel],
      ['Prawa roszady', report.castlingLabel],
      ['Bicie w przelocie (ep)', report.enPassant === '-' ? 'Brak (-)' : report.enPassant],
      ['Półruchy / ruch', String(report.halfmove) + ' / ' + String(report.fullmove)],
      ['Liczba bierek', pieceSummary],
      ['Bilans materiału', materialText],
      ['Debiut ECO', openingText],
    ];

    for (let i = 0; i < rows.length; i += 1) {
      const item = createEl(doc, 'div', 'fen-sandbox__dl-row');
      item.appendChild(createEl(doc, 'dt', 'fen-sandbox__dt', rows[i][0]));
      item.appendChild(createEl(doc, 'dd', 'fen-sandbox__dd', rows[i][1]));
      dl.appendChild(item);
    }

    metaEl.appendChild(dl);
    return true;
  }

  async function copyTextToClipboard(text) {
    if (typeof text !== 'string' || !text) return false;
    if (typeof navigator !== 'undefined' && navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
      try {
        await navigator.clipboard.writeText(text);
        return true;
      } catch (_) {
        // Fallback to temporary textarea copy below.
      }
    }
    if (typeof document === 'undefined' || !document.body || typeof document.execCommand !== 'function') {
      return false;
    }
    const helper = document.createElement('textarea');
    helper.value = text;
    helper.setAttribute('readonly', '');
    helper.style.position = 'fixed';
    helper.style.left = '-9999px';
    helper.style.top = '0';
    document.body.appendChild(helper);
    try {
      helper.select();
      return Boolean(document.execCommand('copy'));
    } catch (_) {
      return false;
    } finally {
      helper.remove();
    }
  }

  let initialized = false;
  let lastNormalizedFen = START_FEN;

  function initSandbox() {
    if (initialized || typeof document === 'undefined') return false;
    const panel = document.getElementById('fen-sandbox-panel');
    if (!panel) return false;
    initialized = true;

    // Keep #fen-sandbox-panel at the bottom of #view-live so the main chessboard stays first.
    const viewLive = document.getElementById('view-live');
    if (viewLive && panel.parentElement === viewLive && viewLive.lastElementChild !== panel) {
      viewLive.appendChild(panel);
    }

    const presetsHost = document.getElementById('fen-sandbox-presets');
    const inputEl = document.getElementById('fen-sandbox-input');
    const analyzeBtn = document.getElementById('fen-sandbox-analyze');
    const copyBtn = document.getElementById('fen-sandbox-copy');
    const clearBtn = document.getElementById('fen-sandbox-clear');
    const statusEl = document.getElementById('fen-sandbox-status');
    const boardEl = document.getElementById('fen-sandbox-board');
    const metaEl = document.getElementById('fen-sandbox-meta');

    function setStatus(message, isError) {
      if (!statusEl) return;
      statusEl.textContent = message || '';
      if (statusEl.classList) {
        statusEl.classList.toggle('fen-sandbox__status--error', Boolean(isError));
      }
    }

    function runAnalysis(rawValue, announceStatus) {
      const report = inspectPosition(rawValue);
      renderBoard(boardEl, report.parsed);
      renderReport(metaEl, report);

      if (report.valid) {
        lastNormalizedFen = report.normalizedFen;
        if (copyBtn) copyBtn.disabled = false;
        if (announceStatus) {
          setStatus(
            report.inputType === 'uci'
              ? 'Przeanalizowano sekwencję UCI (' + report.plies + ' półruchów).'
              : 'Pozycja FEN jest poprawna.',
            false
          );
        }
      } else {
        lastNormalizedFen = '';
        if (copyBtn) copyBtn.disabled = true;
        if (announceStatus) {
          setStatus(report.error, true);
        }
      }
      return report;
    }

    if (presetsHost) {
      clearNode(presetsHost);
      for (let i = 0; i < SANDBOX_PRESETS.length; i += 1) {
        const preset = SANDBOX_PRESETS[i];
        const btn = createEl(document, 'button', 'secondary fen-sandbox__preset-btn', preset.name);
        btn.type = 'button';
        btn.setAttribute('data-preset-id', preset.id);
        btn.setAttribute('title', preset.description);
        btn.addEventListener('click', function () {
          if (inputEl) inputEl.value = preset.value;
          runAnalysis(preset.value, true);
        });
        presetsHost.appendChild(btn);
      }
    }

    if (analyzeBtn) {
      analyzeBtn.addEventListener('click', function () {
        const value = inputEl ? inputEl.value : '';
        runAnalysis(value, true);
      });
    }

    if (copyBtn) {
      copyBtn.addEventListener('click', async function () {
        if (!lastNormalizedFen) {
          setStatus('Brak poprawnego FEN do skopiowania.', true);
          return;
        }
        const ok = await copyTextToClipboard(lastNormalizedFen);
        setStatus(
          ok
            ? 'Skopiowano znormalizowany FEN do schowka.'
            : 'Nie udało się skopiować FEN — zaznacz tekst ręcznie.',
          !ok
        );
      });
    }

    if (clearBtn) {
      clearBtn.addEventListener('click', function () {
        if (inputEl) {
          inputEl.value = '';
          inputEl.focus();
        }
        lastNormalizedFen = '';
        if (copyBtn) copyBtn.disabled = true;
        renderBoard(boardEl, null);
        clearNode(metaEl);
        setStatus('Wyczyszczono pole wejściowe.', false);
      });
    }

    if (inputEl) {
      inputEl.addEventListener('keydown', function (event) {
        if ((event.ctrlKey || event.metaKey) && event.key === 'Enter') {
          event.preventDefault();
          runAnalysis(inputEl.value, true);
        }
      });
      if (!inputEl.value.trim()) {
        inputEl.value = START_FEN;
      }
      runAnalysis(inputEl.value, false);
    }

    return true;
  }

  const api = Object.freeze({
    START_FEN,
    PIECE_VALUES,
    PIECE_UNICODE,
    PIECE_NAMES_PL,
    SANDBOX_PRESETS,
    parseAndValidateFen,
    buildNormalizedFen,
    applyUciSequence,
    inspectPosition,
    renderBoard,
    renderReport,
    initSandbox,
  });

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  }
  if (root && typeof root === 'object') {
    root.ArenaFenSandbox = api;
  }
  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', initSandbox, { once: true });
    } else {
      initSandbox();
    }
  }
})(typeof window !== 'undefined' ? window : globalThis);
