/* Issue #676: Client-side ECO opening recognition and blunder summary card for live & replay views. */
(function (root) {
  'use strict';

  const START_FEN = 'rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1';
  const PIECE_VALUES = Object.freeze({ p: 1, n: 3, b: 3, r: 5, q: 9, k: 0 });
  const DEFAULT_BLUNDER_THRESHOLD = 3.0;
  const UCI_RE = /^[a-h][1-8][a-h][1-8][qrbn]?$/i;
  const PGN_MOVE_NUM_RE = /^\d+\.(\.\.)?$/;
  const PGN_RESULT_TOKENS = new Set(['1-0', '0-1', '1/2-1/2', '*']);

  function defineOpening(eco, name, plName, uciStr, sanStr) {
    return Object.freeze({
      eco,
      name,
      plName,
      uci: Object.freeze(uciStr.split(' ')),
      san: Object.freeze(sanStr.split(' ')),
    });
  }

  /**
   * Deterministic ECO opening book (A00-E99) stored in canonical UCI + SAN notation.
   */
  const ECO_BOOK = Object.freeze([
    // A00-A99: Flank Openings & Irregular/Indian systems
    defineOpening('A00', 'Polish Opening', 'Otwarcie polskie (Orangutan)', 'b2b4', 'b4'),
    defineOpening('A00', 'Grob Opening', 'Atak Groba', 'g2g4', 'g4'),
    defineOpening('A00', 'Hungarian Opening', 'Otwarcie węgierskie', 'g2g3', 'g3'),
    defineOpening('A01', 'Nimzo-Larsen Attack', 'Atak Nimzowitscha-Larsena', 'b2b3', 'b3'),
    defineOpening('A02', "Bird's Opening", 'Otwarcie Birda', 'f2f4', 'f4'),
    defineOpening('A03', "Bird's Opening: Dutch Variation", 'Otwarcie Birda, wariant holenderski', 'f2f4 d7d5', 'f4 d5'),
    defineOpening('A04', 'Réti Opening', 'Otwarcie Rétiego', 'g1f3', 'Nf3'),
    defineOpening('A05', "Réti Opening: King's Indian Attack", 'Otwarcie Rétiego, wariant 1...Sf6', 'g1f3 g8f6', 'Nf3 Nf6'),
    defineOpening('A06', 'Réti Opening: Classical', 'Otwarcie Rétiego, wariant 1...d5', 'g1f3 d7d5', 'Nf3 d5'),
    defineOpening('A09', 'Réti Opening: Advance Variation', 'Otwarcie Rétiego, wariant c4', 'g1f3 d7d5 c2c4', 'Nf3 d5 c4'),
    defineOpening('A10', 'English Opening', 'Otwarcie angielskie', 'c2c4', 'c4'),
    defineOpening('A13', 'English Opening: Agincourt Defense', 'Otwarcie angielskie, obrona Agincourt', 'c2c4 e7e6', 'c4 e6'),
    defineOpening('A15', 'English Opening: Anglo-Indian Defense', 'Otwarcie angielskie, obrona anglo-indyjska', 'c2c4 g8f6', 'c4 Nf6'),
    defineOpening('A20', 'English Opening: Reversed Sicilian', 'Otwarcie angielskie, odwrócona sycylijska', 'c2c4 e7e5', 'c4 e5'),
    defineOpening('A30', 'English Opening: Symmetrical Variation', 'Otwarcie angielskie, wariant symetryczny', 'c2c4 c7c5', 'c4 c5'),
    defineOpening('A40', "Queen's Pawn Game", 'Partia pionka hetmańskiego', 'd2d4', 'd4'),
    defineOpening('A45', 'Indian Defense', 'Obrona indyjska', 'd2d4 g8f6', 'd4 Nf6'),
    defineOpening('A45', 'Trompowsky Attack', 'Atak Trompowskiego', 'd2d4 g8f6 c1g5', 'd4 Nf6 Bg5'),
    defineOpening('A56', 'Benoni Defense', 'Obrona Benoni', 'd2d4 g8f6 c2c4 c7c5', 'd4 Nf6 c4 c5'),
    defineOpening('A80', 'Dutch Defense', 'Obrona holenderska', 'd2d4 f7f5', 'd4 f5'),

    // B00-B99: Semi-Open Games
    defineOpening('B00', "King's Pawn Game", 'Partia pionka królewskiego', 'e2e4', 'e4'),
    defineOpening('B01', 'Scandinavian Defense', 'Obrona skandynawska', 'e2e4 d7d5', 'e4 d5'),
    defineOpening('B01', 'Scandinavian Defense: Mieses-Kotrc', 'Obrona skandynawska (2.exd5 Hxd5)', 'e2e4 d7d5 e4d5 d8d5', 'e4 d5 exd5 Qxd5'),
    defineOpening('B02', "Alekhine's Defense", 'Obrona Alechina', 'e2e4 g8f6', 'e4 Nf6'),
    defineOpening('B06', 'Modern Defense', 'Obrona nowoczesna', 'e2e4 g7g6', 'e4 g6'),
    defineOpening('B07', 'Pirc Defense', 'Obrona Pirca', 'e2e4 d7d6', 'e4 d6'),
    defineOpening('B07', 'Pirc Defense: Classical Setup', 'Obrona Pirca, wariant klasyczny', 'e2e4 d7d6 d2d4 g8f6 b1c3', 'e4 d6 d4 Nf6 Nc3'),
    defineOpening('B10', 'Caro-Kann Defense', 'Obrona Caro-Kann', 'e2e4 c7c6', 'e4 c6'),
    defineOpening('B12', 'Caro-Kann Defense: Advance Variation', 'Obrona Caro-Kann, wariant zamknięty', 'e2e4 c7c6 d2d4 d7d5 e4e5', 'e4 c6 d4 d5 e5'),
    defineOpening('B13', 'Caro-Kann Defense: Exchange Variation', 'Obrona Caro-Kann, wariant wymienny', 'e2e4 c7c6 d2d4 d7d5 e4d5 c6d5', 'e4 c6 d4 d5 exd5 cxd5'),
    defineOpening('B20', 'Sicilian Defense', 'Obrona sycylijska', 'e2e4 c7c5', 'e4 c5'),
    defineOpening('B23', 'Sicilian Defense: Closed', 'Obrona sycylijska, wariant zamknięty', 'e2e4 c7c5 b1c3', 'e4 c5 Nc3'),
    defineOpening('B30', 'Sicilian Defense: Old Sicilian', 'Obrona sycylijska, wariant 2...Sc6', 'e2e4 c7c5 g1f3 b8c6', 'e4 c5 Nf3 Nc6'),
    defineOpening('B32', 'Sicilian Defense: Open', 'Obrona sycylijska, wariant otwarty', 'e2e4 c7c5 g1f3 b8c6 d2d4 c5d4 f3d4', 'e4 c5 Nf3 Nc6 d4 cxd4 Nxd4'),
    defineOpening('B40', 'Sicilian Defense: French Variation', 'Obrona sycylijska, wariant 2...e6', 'e2e4 c7c5 g1f3 e7e6', 'e4 c5 Nf3 e6'),
    defineOpening('B50', 'Sicilian Defense: Modern', 'Obrona sycylijska, wariant 2...d6', 'e2e4 c7c5 g1f3 d7d6', 'e4 c5 Nf3 d6'),
    defineOpening('B70', 'Sicilian Defense: Dragon Variation', 'Obrona sycylijska, wariant smoczy', 'e2e4 c7c5 g1f3 d7d6 d2d4 c5d4 f3d4 g8f6 b1c3 g7g6', 'e4 c5 Nf3 d6 d4 cxd4 Nxd4 Nf6 Nc3 g6'),
    defineOpening('B90', 'Sicilian Defense: Najdorf Variation', 'Obrona sycylijska, wariant Najdorfa', 'e2e4 c7c5 g1f3 d7d6 d2d4 c5d4 f3d4 g8f6 b1c3 a7a6', 'e4 c5 Nf3 d6 d4 cxd4 Nxd4 Nf6 Nc3 a6'),

    // C00-C99: Open Games & French Defense
    defineOpening('C00', 'French Defense', 'Obrona francuska', 'e2e4 e7e6', 'e4 e6'),
    defineOpening('C01', 'French Defense: Exchange Variation', 'Obrona francuska, wariant wymienny', 'e2e4 e7e6 d2d4 d7d5 e4d5 e6d5', 'e4 e6 d4 d5 exd5 exd5'),
    defineOpening('C02', 'French Defense: Advance Variation', 'Obrona francuska, wariant zamknięty', 'e2e4 e7e6 d2d4 d7d5 e4e5', 'e4 e6 d4 d5 e5'),
    defineOpening('C20', "King's Pawn Game", 'Partia otwarta', 'e2e4 e7e5', 'e4 e5'),
    defineOpening('C23', "Bishop's Opening", 'Debiut gońca', 'e2e4 e7e5 f1c4', 'e4 e5 Bc4'),
    defineOpening('C25', 'Vienna Game', 'Partia wiedeńska', 'e2e4 e7e5 b1c3', 'e4 e5 Nc3'),
    defineOpening('C30', "King's Gambit", 'Gambit królewski', 'e2e4 e7e5 f2f4', 'e4 e5 f4'),
    defineOpening('C40', "King's Knight Opening", 'Debiut skoczka królewskiego', 'e2e4 e7e5 g1f3', 'e4 e5 Nf3'),
    defineOpening('C41', 'Philidor Defense', 'Obrona Philidora', 'e2e4 e7e5 g1f3 d7d6', 'e4 e5 Nf3 d6'),
    defineOpening('C42', "Petrov's Defense", 'Partia rosyjska (obrona Pietrowa)', 'e2e4 e7e5 g1f3 g8f6', 'e4 e5 Nf3 Nf6'),
    defineOpening('C44', "King's Pawn Game: Open", 'Partia otwarta (2.Sf3 Sc6)', 'e2e4 e7e5 g1f3 b8c6', 'e4 e5 Nf3 Nc6'),
    defineOpening('C45', 'Scotch Game', 'Partia szkocka', 'e2e4 e7e5 g1f3 b8c6 d2d4 e5d4 f3d4', 'e4 e5 Nf3 Nc6 d4 exd4 Nxd4'),
    defineOpening('C47', 'Four Knights Game', 'Partia czterech skoczków', 'e2e4 e7e5 g1f3 b8c6 b1c3 g8f6', 'e4 e5 Nf3 Nc6 Nc3 Nf6'),
    defineOpening('C50', 'Italian Game', 'Partia włoska', 'e2e4 e7e5 g1f3 b8c6 f1c4', 'e4 e5 Nf3 Nc6 Bc4'),
    defineOpening('C53', 'Italian Game: Giuoco Piano', 'Partia włoska, Giuoco Piano', 'e2e4 e7e5 g1f3 b8c6 f1c4 f8c5 c2c3', 'e4 e5 Nf3 Nc6 Bc4 Bc5 c3'),
    defineOpening('C55', 'Italian Game: Two Knights Defense', 'Obrona dwóch skoczków', 'e2e4 e7e5 g1f3 b8c6 f1c4 g8f6', 'e4 e5 Nf3 Nc6 Bc4 Nf6'),
    defineOpening('C60', 'Ruy Lopez', 'Partia hiszpańska', 'e2e4 e7e5 g1f3 b8c6 f1b5', 'e4 e5 Nf3 Nc6 Bb5'),
    defineOpening('C65', 'Ruy Lopez: Berlin Defense', 'Partia hiszpańska, obrona berlińska', 'e2e4 e7e5 g1f3 b8c6 f1b5 g8f6', 'e4 e5 Nf3 Nc6 Bb5 Nf6'),
    defineOpening('C70', 'Ruy Lopez: Morphy Defense', 'Partia hiszpańska, obrona Morphy’ego', 'e2e4 e7e5 g1f3 b8c6 f1b5 a7a6', 'e4 e5 Nf3 Nc6 Bb5 a6'),

    // D00-D99: Closed & Semi-Closed Games
    defineOpening('D00', "Queen's Pawn Game", 'Partia zamknięta (1.d4 d5)', 'd2d4 d7d5', 'd4 d5'),
    defineOpening('D02', 'London System', 'System londyński', 'd2d4 d7d5 c1f4', 'd4 d5 Bf4'),
    defineOpening('D02', 'London System: Classical', 'System londyński (2.Sf3 Sf6 3.Gf4)', 'd2d4 d7d5 g1f3 g8f6 c1f4', 'd4 d5 Nf3 Nf6 Bf4'),
    defineOpening('D06', "Queen's Gambit", 'Gambit hetmański', 'd2d4 d7d5 c2c4', 'd4 d5 c4'),
    defineOpening('D10', 'Slav Defense', 'Obrona słowiańska', 'd2d4 d7d5 c2c4 c7c6', 'd4 d5 c4 c6'),
    defineOpening('D20', "Queen's Gambit Accepted", 'Przyjęty gambit hetmański', 'd2d4 d7d5 c2c4 d5c4', 'd4 d5 c4 dxc4'),
    defineOpening('D30', "Queen's Gambit Declined", 'Odrzucony gambit hetmański', 'd2d4 d7d5 c2c4 e7e6', 'd4 d5 c4 e6'),
    defineOpening('D35', "Queen's Gambit Declined: Exchange Variation", 'Odrzucony gambit hetmański, wariant wymienny', 'd2d4 d7d5 c2c4 e7e6 b1c3 g8f6 c4d5 e6d5', 'd4 d5 c4 e6 Nc3 Nf6 cxd5 exd5'),
    defineOpening('D80', 'Grünfeld Defense', 'Obrona Grünfelda', 'd2d4 g8f6 c2c4 g7g6 b1c3 d7d5', 'd4 Nf6 c4 g6 Nc3 d5'),

    // E00-E99: Indian Defenses
    defineOpening('E00', 'Catalan Opening', 'Partia katalońska', 'd2d4 g8f6 c2c4 e7e6 g2g3', 'd4 Nf6 c4 e6 g3'),
    defineOpening('E12', "Queen's Indian Defense", 'Obrona hetmańsko-indyjska', 'd2d4 g8f6 c2c4 e7e6 g1f3 b7b6', 'd4 Nf6 c4 e6 Nf3 b6'),
    defineOpening('E20', 'Nimzo-Indian Defense', 'Obrona Nimzowitscha', 'd2d4 g8f6 c2c4 e7e6 b1c3 f8b4', 'd4 Nf6 c4 e6 Nc3 Bb4'),
    defineOpening('E60', "King's Indian Defense", 'Obrona królewsko-indyjska', 'd2d4 g8f6 c2c4 g7g6', 'd4 Nf6 c4 g6'),
    defineOpening('E70', "King's Indian Defense: Classical", 'Obrona królewsko-indyjska, wariant klasyczny', 'd2d4 g8f6 c2c4 g7g6 b1c3 f8g7 e2e4 d7d6', 'd4 Nf6 c4 g6 Nc3 Bg7 e4 d6'),
  ]);

  function round1(value) {
    return Math.round(value * 10) / 10;
  }

  function formatEvalDelta(value) {
    if (!Number.isFinite(value) || Math.abs(value) < 0.05) return '0.0';
    return (value > 0 ? '+' : '') + value.toFixed(1);
  }

  function normalizeSan(token) {
    if (typeof token !== 'string') return '';
    let s = token.trim();
    if (!s) return '';
    s = s.replace(/[+#!?]+$/g, '');
    if (s === '0-0-0') return 'O-O-O';
    if (s === '0-0') return 'O-O';
    return s;
  }

  function normalizeUci(token) {
    if (typeof token !== 'string') return '';
    const trimmed = token.trim().toLowerCase();
    return UCI_RE.test(trimmed) ? trimmed : '';
  }

  function parsePgnMoves(pgnText) {
    if (typeof pgnText !== 'string' || !pgnText.trim()) return [];
    const lines = pgnText.replace(/\r\n?/g, '\n').split('\n');
    const bodyLines = [];
    let inHeaders = true;
    for (let i = 0; i < lines.length; i += 1) {
      const stripped = lines[i].trim();
      if (inHeaders) {
        if (/^\[[A-Za-z0-9_]+\s+"[^"]*"\]$/.test(stripped)) continue;
        if (!stripped) continue;
        inHeaders = false;
      }
      bodyLines.push(lines[i]);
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

  function extractMoveToken(entry) {
    if (typeof entry === 'string') {
      const uci = normalizeUci(entry);
      if (uci) return { uci, san: '' };
      return { uci: '', san: normalizeSan(entry) };
    }
    if (entry && typeof entry === 'object') {
      const uci = normalizeUci(entry.uci) || normalizeUci(entry.move);
      const san = normalizeSan(entry.san) || (!uci ? normalizeSan(entry.move) : '');
      return { uci, san };
    }
    return { uci: '', san: '' };
  }

  function normalizeMoveSequence(moves) {
    if (typeof moves === 'string') {
      const trimmed = moves.trim();
      if (!trimmed) return [];
      const tokens = parsePgnMoves(trimmed);
      return tokens.map(extractMoveToken);
    }
    if (!Array.isArray(moves) || moves.length === 0) return [];
    const out = [];
    for (let i = 0; i < moves.length; i += 1) {
      out.push(extractMoveToken(moves[i]));
    }
    return out;
  }

  /**
   * Pure helper: longest-prefix ECO classification over UCI (or SAN fallback) moves.
   * Returns { eco, name, plName, matchedPlies, sequence, sanSequence } or null.
   */
  function classifyOpening(moves) {
    const normalized = normalizeMoveSequence(moves);
    if (normalized.length === 0) return null;

    let best = null;
    for (let b = 0; b < ECO_BOOK.length; b += 1) {
      const entry = ECO_BOOK[b];
      const len = entry.uci.length;
      if (len > normalized.length) continue;
      if (best && len <= best.uci.length) continue;

      let matched = true;
      for (let i = 0; i < len; i += 1) {
        const tok = normalized[i];
        if (tok.uci) {
          if (tok.uci !== entry.uci[i]) {
            matched = false;
            break;
          }
        } else if (tok.san) {
          if (tok.san !== entry.san[i]) {
            matched = false;
            break;
          }
        } else {
          matched = false;
          break;
        }
      }
      if (matched) {
        best = entry;
      }
    }

    if (!best) return null;
    return {
      eco: best.eco,
      name: best.name,
      plName: best.plName,
      matchedPlies: best.uci.length,
      sequence: best.uci.slice(),
      sanSequence: best.san.slice(),
    };
  }

  // --- Safe standalone material-evaluation fallback (used if window.ArenaEvalBar is absent) ---

  function evaluateFenMaterialFallback(fen) {
    if (typeof fen !== 'string') return { valid: false, balance: 0, label: '0.0' };
    const trimmed = fen.trim();
    if (!trimmed) return { valid: false, balance: 0, label: '0.0' };
    const boardPart = trimmed.split(/\s+/)[0];
    if (!boardPart) return { valid: false, balance: 0, label: '0.0' };
    const ranks = boardPart.split('/');
    if (ranks.length !== 8) return { valid: false, balance: 0, label: '0.0' };

    let white = 0;
    let black = 0;
    for (let r = 0; r < 8; r += 1) {
      const rank = ranks[r];
      if (!rank) return { valid: false, balance: 0, label: '0.0' };
      let files = 0;
      for (let i = 0; i < rank.length; i += 1) {
        const ch = rank[i];
        if (ch >= '1' && ch <= '8') {
          files += ch.charCodeAt(0) - 48;
        } else {
          const lower = ch.toLowerCase();
          if (!Object.prototype.hasOwnProperty.call(PIECE_VALUES, lower)) {
            return { valid: false, balance: 0, label: '0.0' };
          }
          const value = PIECE_VALUES[lower];
          if (ch === lower) black += value;
          else white += value;
          files += 1;
        }
      }
      if (files !== 8) return { valid: false, balance: 0, label: '0.0' };
    }

    const balance = round1(white - black);
    return { valid: true, white, black, balance, label: formatEvalDelta(balance) };
  }

  function parseBoardGridFallback(fen) {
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

  function serializeBoardGridFallback(grid, sideToMove) {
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

  function applyUciToFenFallback(fen, uci) {
    const clean = normalizeUci(uci);
    if (!clean) return null;
    const grid = parseBoardGridFallback(fen);
    if (!grid) return null;

    const fromCol = clean.charCodeAt(0) - 97;
    const fromRow = 8 - Number(clean[1]);
    const toCol = clean.charCodeAt(2) - 97;
    const toRow = 8 - Number(clean[3]);
    const promo = clean.length === 5 ? clean[4] : '';

    const piece = grid[fromRow][fromCol];
    if (!piece) return null;

    const isWhite = piece === piece.toUpperCase();
    const lower = piece.toLowerCase();

    if (lower === 'p' && fromCol !== toCol && !grid[toRow][toCol]) {
      grid[fromRow][toCol] = '';
    }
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
    return serializeBoardGridFallback(grid, nextSide);
  }

  function reconstructFensFallback(moveObjects, startFen) {
    const baseFen = typeof startFen === 'string' && evaluateFenMaterialFallback(startFen).valid ? startFen : START_FEN;
    const list = Array.isArray(moveObjects) ? moveObjects : [];
    const result = [{ fen: baseFen, ply: 0, san: '', uci: '', color: '' }];
    let currentFen = baseFen;

    for (let i = 0; i < list.length; i += 1) {
      const move = list[i];
      if (!move || typeof move !== 'object') continue;
      const explicitFen = move.fen || move.after_fen;
      let nextFen = null;
      if (typeof explicitFen === 'string' && evaluateFenMaterialFallback(explicitFen).valid) {
        nextFen = explicitFen;
      } else if (typeof move.uci === 'string') {
        nextFen = applyUciToFenFallback(currentFen, move.uci);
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

  function computeAdvantageSeriesFallback(fens, threshold) {
    if (!Array.isArray(fens) || fens.length === 0) {
      return {
        points: [],
        turningPoints: [],
        blunders: [],
        current: { valid: false, balance: 0, label: '0.0' },
        threshold,
      };
    }

    const points = [];
    const turningPoints = [];
    let prevBalance = 0;
    let prevValid = false;

    for (let i = 0; i < fens.length; i += 1) {
      const entry = fens[i];
      const isObj = entry !== null && typeof entry === 'object';
      const fenStr = isObj ? entry.fen || entry.after_fen || '' : entry;
      const ev = evaluateFenMaterialFallback(fenStr);
      const delta = i === 0 || !ev.valid || !prevValid ? 0 : round1(ev.balance - prevBalance);
      const absDelta = round1(Math.abs(delta));
      const isBlunder = i > 0 && ev.valid && prevValid && absDelta >= threshold;
      const swingDirection = delta > 0 ? 'white' : delta < 0 ? 'black' : 'even';

      const point = {
        index: i,
        ply: isObj && typeof entry.ply === 'number' ? entry.ply : i,
        fen: typeof fenStr === 'string' ? fenStr : '',
        valid: ev.valid,
        balance: ev.balance,
        label: ev.label,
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
      prevBalance = ev.balance;
      prevValid = ev.valid;
    }

    return {
      points,
      turningPoints,
      blunders: turningPoints,
      current: points[points.length - 1],
      threshold,
    };
  }

  function looksLikeFenSeries(items) {
    if (!Array.isArray(items) || items.length === 0) return false;
    let validCount = 0;
    for (let i = 0; i < items.length; i += 1) {
      const entry = items[i];
      const candidate =
        typeof entry === 'string'
          ? entry
          : (entry && typeof entry === 'object' ? entry.fen || entry.after_fen || '' : '');
      if (typeof candidate === 'string' && candidate.indexOf('/') !== -1 && evaluateFenMaterialFallback(candidate).valid) {
        validCount += 1;
      }
    }
    return validCount >= 2 || (items.length === 1 && validCount === 1);
  }

  function normalizeMovesForReconstruct(moves) {
    if (!Array.isArray(moves)) return [];
    const out = [];
    for (let i = 0; i < moves.length; i += 1) {
      const entry = moves[i];
      if (typeof entry === 'string') {
        const uci = normalizeUci(entry);
        if (uci) out.push({ uci, ply: i + 1, san: '', color: i % 2 === 0 ? 'white' : 'black' });
      } else if (entry && typeof entry === 'object') {
        const uci = normalizeUci(entry.uci) || normalizeUci(entry.move);
        const fen = typeof entry.fen === 'string' ? entry.fen : (typeof entry.after_fen === 'string' ? entry.after_fen : '');
        if (!uci && !fen) continue;
        out.push({
          uci,
          fen,
          after_fen: fen,
          ply: typeof entry.ply === 'number' ? entry.ply : i + 1,
          san: typeof entry.san === 'string' ? entry.san : '',
          color: typeof entry.color === 'string' ? entry.color : (i % 2 === 0 ? 'white' : 'black'),
        });
      }
    }
    return out;
  }

  function resolveThreshold(options, evalBar) {
    const opts = options && typeof options === 'object' ? options : {};
    const candidate = opts.blunderThreshold !== undefined ? opts.blunderThreshold : opts.threshold;
    if (typeof candidate === 'number' && Number.isFinite(candidate) && candidate > 0) {
      return candidate;
    }
    if (
      evalBar &&
      typeof evalBar.DEFAULT_BLUNDER_THRESHOLD === 'number' &&
      Number.isFinite(evalBar.DEFAULT_BLUNDER_THRESHOLD) &&
      evalBar.DEFAULT_BLUNDER_THRESHOLD > 0
    ) {
      return evalBar.DEFAULT_BLUNDER_THRESHOLD;
    }
    return DEFAULT_BLUNDER_THRESHOLD;
  }

  function toSwingRecord(pt) {
    const side = pt.delta < 0 ? 'white' : pt.delta > 0 ? 'black' : 'even';
    return {
      ply: typeof pt.ply === 'number' ? pt.ply : pt.index,
      delta: round1(pt.delta),
      absDelta: round1(pt.absDelta),
      balance: round1(pt.balance),
      label: formatEvalDelta(pt.delta),
      san: typeof pt.san === 'string' ? pt.san : '',
      uci: typeof pt.uci === 'string' ? pt.uci : '',
      side,
      swingDirection: pt.swingDirection || (pt.delta > 0 ? 'white' : pt.delta < 0 ? 'black' : 'even'),
      isBlunder: Boolean(pt.isBlunder),
    };
  }

  /**
   * Pure helper: summarizes turning points / blunders (for White & Black) and the largest swing.
   * Uses window.ArenaEvalBar.computeAdvantageSeries when available, with a safe standalone fallback.
   */
  function summarizeBlunders(moves, options) {
    const opts = options && typeof options === 'object' ? options : {};
    const evalBar =
      opts.evalBar !== undefined
        ? opts.evalBar
        : (root && typeof root === 'object' && root.ArenaEvalBar ? root.ArenaEvalBar : null);
    const threshold = resolveThreshold(opts, evalBar);
    const startFen = typeof opts.startFen === 'string' ? opts.startFen : START_FEN;

    const useEvalBar = Boolean(evalBar && typeof evalBar.computeAdvantageSeries === 'function');
    let fenSeries = [];

    if (Array.isArray(opts.fens) && opts.fens.length > 0) {
      fenSeries = opts.fens;
    } else if (looksLikeFenSeries(moves)) {
      fenSeries = moves;
    } else if (Array.isArray(moves) && moves.length > 0) {
      const normalizedMoves = normalizeMovesForReconstruct(moves);
      if (normalizedMoves.length > 0) {
        if (useEvalBar && typeof evalBar.reconstructFensFromMoves === 'function') {
          fenSeries = evalBar.reconstructFensFromMoves(normalizedMoves, startFen);
        } else {
          fenSeries = reconstructFensFallback(normalizedMoves, startFen);
        }
      }
    }

    if (!Array.isArray(fenSeries) || fenSeries.length === 0) {
      return {
        total: 0,
        white: 0,
        black: 0,
        turningPoints: [],
        blunders: [],
        largestSwing: null,
        threshold,
        plies: 0,
        currentBalance: 0,
        currentLabel: '0.0',
        source: useEvalBar ? 'eval-bar' : 'fallback',
      };
    }

    const series = useEvalBar
      ? evalBar.computeAdvantageSeries(fenSeries, { blunderThreshold: threshold })
      : computeAdvantageSeriesFallback(fenSeries, threshold);

    const points = series && Array.isArray(series.points) ? series.points : [];
    const turningPoints = [];
    let white = 0;
    let black = 0;
    let largestSwing = null;

    for (let i = 1; i < points.length; i += 1) {
      const pt = points[i];
      if (!pt || !pt.valid) continue;
      const absDelta = typeof pt.absDelta === 'number' ? pt.absDelta : Math.abs(pt.delta || 0);
      if (absDelta > 0) {
        if (!largestSwing || absDelta > largestSwing.absDelta) {
          largestSwing = toSwingRecord(pt);
        }
      }
      if (pt.isBlunder) {
        const rec = toSwingRecord(pt);
        turningPoints.push(rec);
        if (rec.side === 'white') white += 1;
        else if (rec.side === 'black') black += 1;
      }
    }

    const current = series && series.current ? series.current : { balance: 0, label: '0.0' };
    return {
      total: turningPoints.length,
      white,
      black,
      turningPoints,
      blunders: turningPoints,
      largestSwing,
      threshold,
      plies: Math.max(0, points.length - 1),
      currentBalance: typeof current.balance === 'number' ? round1(current.balance) : 0,
      currentLabel: typeof current.label === 'string' ? current.label : formatEvalDelta(current.balance || 0),
      source: useEvalBar ? 'eval-bar' : 'fallback',
    };
  }

  // --- Safe DOM rendering (strictly createElement + textContent, zero raw HTML sinks) ---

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

  function formatSidePl(side) {
    if (side === 'white') return 'Białe';
    if (side === 'black') return 'Czarne';
    return '—';
  }

  function renderSummaryCard(container, opening, blunders, options) {
    if (!container || typeof document === 'undefined') return;
    const opts = options && typeof options === 'object' ? options : {};
    const titleText = typeof opts.title === 'string' && opts.title ? opts.title : 'Debiut ECO i zwroty';
    const summary = blunders && typeof blunders === 'object' ? blunders : summarizeBlunders([]);

    container.setAttribute('data-eco', opening ? opening.eco : '');
    container.setAttribute('data-blunders', String(summary.total));
    container.setAttribute('data-blunders-white', String(summary.white));
    container.setAttribute('data-blunders-black', String(summary.black));

    clearChildren(container);

    const header = createEl('div', 'eco-summary-card__header');
    header.appendChild(createEl('strong', 'eco-summary-card__title', titleText));
    const badgeClass = opening
      ? 'eco-summary-card__eco-badge eco-summary-card__eco-badge--matched'
      : 'eco-summary-card__eco-badge eco-summary-card__eco-badge--unknown';
    header.appendChild(createEl('span', badgeClass, opening ? opening.eco : 'ECO —'));
    container.appendChild(header);

    const openingBox = createEl('div', 'eco-summary-card__opening');
    if (opening) {
      openingBox.appendChild(
        createEl('div', 'eco-summary-card__opening-name', opening.eco + ' · ' + opening.name)
      );
      openingBox.appendChild(
        createEl(
          'div',
          'eco-summary-card__opening-sub',
          opening.plName + ' · dopasowano ' + opening.matchedPlies + ' półruchów'
        )
      );
    } else if (summary.plies > 0 || opts.hasMoves) {
      openingBox.appendChild(createEl('div', 'eco-summary-card__opening-name', 'Nierozpoznany debiut'));
      openingBox.appendChild(
        createEl('div', 'eco-summary-card__opening-sub', 'Brak dopasowania w bazie ECO (A00–E99)')
      );
    } else {
      openingBox.appendChild(createEl('div', 'eco-summary-card__opening-name', 'Oczekiwanie na otwarcie'));
      openingBox.appendChild(
        createEl('div', 'eco-summary-card__opening-sub', 'Brak ruchów do klasyfikacji ECO')
      );
    }
    container.appendChild(openingBox);

    const statsGrid = createEl('div', 'eco-summary-card__blunders');
    const totalMod =
      summary.total > 0
        ? ' eco-summary-stat--warn'
        : summary.plies > 0
          ? ' eco-summary-stat--clean'
          : '';
    const statSpecs = [
      ['Zwroty (≥' + summary.threshold + ')', String(summary.total), 'total', totalMod],
      ['Białe', String(summary.white), 'white', summary.white > 0 ? ' eco-summary-stat--warn' : ''],
      ['Czarne', String(summary.black), 'black', summary.black > 0 ? ' eco-summary-stat--warn' : ''],
    ];

    for (let i = 0; i < statSpecs.length; i += 1) {
      const spec = statSpecs[i];
      const cell = createEl('div', 'eco-summary-stat' + spec[3]);
      cell.setAttribute('data-eco-stat', spec[2]);
      cell.appendChild(createEl('span', 'eco-summary-stat__label', spec[0]));
      cell.appendChild(createEl('strong', 'eco-summary-stat__value', spec[1]));
      statsGrid.appendChild(cell);
    }
    container.appendChild(statsGrid);

    let swingText = 'Podsumowanie zwrotów pojawi się po pierwszych ruchach.';
    if (summary.largestSwing) {
      const s = summary.largestSwing;
      const movePart = s.san ? ' ' + s.san : s.uci ? ' ' + s.uci : '';
      if (s.isBlunder) {
        swingText =
          'Największy zwrot: #' + s.ply + movePart + ' (' + s.label + ', strata: ' + formatSidePl(s.side) + ')';
      } else {
        swingText =
          'Największa zmiana: #' + s.ply + movePart + ' (' + s.label + ', brak blunderów ≥' + summary.threshold + ')';
      }
    } else if (summary.plies > 0) {
      swingText = 'Brak zmian materiału w analizowanych półruchach (' + summary.plies + ').';
    }
    container.appendChild(createEl('p', 'eco-summary-card__swing', swingText));
  }

  function extractReplayMoves(data) {
    if (!data || typeof data !== 'object') return [];
    if (Array.isArray(data.moves) && data.moves.length > 0) return data.moves;
    if (Array.isArray(data.move_telemetry) && data.move_telemetry.length > 0) return data.move_telemetry;
    if (typeof data.inference_metadata_json === 'string' && data.inference_metadata_json.trim()) {
      try {
        const parsed = JSON.parse(data.inference_metadata_json);
        if (Array.isArray(parsed) && parsed.length > 0) return parsed;
      } catch (_) {
        // Ignore malformed metadata JSON.
      }
    }
    const pgn = data.pgn || data.pgn_with_metadata || '';
    if (typeof pgn === 'string' && pgn.trim()) {
      return parsePgnMoves(pgn);
    }
    return [];
  }

  let liveFenHistory = [];

  function syncLiveSummary(fen, moves) {
    const moveList = Array.isArray(moves) ? moves : [];
    const opening = classifyOpening(moveList);

    let blunders;
    if (moveList.length > 0) {
      blunders = summarizeBlunders(moveList);
      liveFenHistory = [];
    } else if (typeof fen === 'string' && evaluateFenMaterialFallback(fen).valid) {
      const lastHist = liveFenHistory[liveFenHistory.length - 1];
      if (!lastHist || fen.split(' ')[0] === START_FEN.split(' ')[0]) {
        liveFenHistory = [{ fen, ply: 0 }];
      } else if (lastHist.fen.split(' ')[0] !== fen.split(' ')[0]) {
        liveFenHistory.push({ fen, ply: liveFenHistory.length });
      }
      blunders = summarizeBlunders([], { fens: liveFenHistory });
    } else {
      blunders = summarizeBlunders([]);
    }

    const host = typeof document !== 'undefined' ? document.getElementById('arena-eco-summary') : null;
    if (host) {
      renderSummaryCard(host, opening, blunders, {
        title: 'Debiut ECO i zwroty',
        hasMoves: moveList.length > 0,
      });
    }
    return { opening, blunders };
  }

  function renderReplaySummaryInto(host, data) {
    if (!host || !data || typeof document === 'undefined') return null;
    const moves = extractReplayMoves(data);
    const opening = classifyOpening(moves);
    const hasExplicitFens = Array.isArray(data.fens) && data.fens.length > 0;
    const startFen = typeof data.start_fen === 'string' && evaluateFenMaterialFallback(data.start_fen).valid
      ? data.start_fen
      : START_FEN;
    let blunders;
    if (hasExplicitFens) {
      blunders = summarizeBlunders(moves, { fens: data.fens, startFen });
    } else {
      blunders = summarizeBlunders(moves, { startFen });
      if (blunders.plies === 0 && typeof data.final_fen === 'string' && evaluateFenMaterialFallback(data.final_fen).valid) {
        blunders = summarizeBlunders([], { fens: [startFen, data.final_fen], startFen });
      }
    }

    const existing = host.querySelector ? host.querySelector('.eco-summary-card--replay') : null;
    if (existing && existing.parentNode) existing.parentNode.removeChild(existing);

    const card = createEl('section', 'eco-summary-card eco-summary-card--replay');
    card.setAttribute('aria-label', 'Debiut ECO i podsumowanie zwrotów (powtórka)');
    renderSummaryCard(card, opening, blunders, {
      title: 'Debiut ECO i zwroty (powtórka)',
      hasMoves: moves.length > 0,
    });

    const anchor = host.querySelector
      ? host.querySelector('.eval-replay-card') ||
        host.querySelector('.move-telemetry-replay') ||
        host.querySelector('.game-export-pgn')
      : null;
    if (anchor && anchor.parentNode === host && typeof host.insertBefore === 'function') {
      host.insertBefore(card, anchor);
    } else if (typeof host.appendChild === 'function') {
      host.appendChild(card);
    }
    return { opening, blunders };
  }

  function installHooks() {
    if (typeof window === 'undefined' || typeof document === 'undefined') return;

    if (typeof window.draw === 'function' && !window.draw.__arenaEcoOpeningsWrapped) {
      const origDraw = window.draw;
      const wrappedDraw = function (fen, moves) {
        const result = origDraw.apply(this, arguments);
        try {
          syncLiveSummary(fen, moves);
        } catch (_) {
          // Never interrupt board rendering.
        }
        return result;
      };
      wrappedDraw.__arenaEcoOpeningsWrapped = true;
      window.draw = wrappedDraw;
    }

    if (
      typeof window.renderGameExportPreview === 'function' &&
      !window.renderGameExportPreview.__arenaEcoOpeningsWrapped
    ) {
      const origPreview = window.renderGameExportPreview;
      const wrappedPreview = function (host, data) {
        const result = origPreview.apply(this, arguments);
        try {
          renderReplaySummaryInto(host, data);
        } catch (_) {
          // Never interrupt replay preview rendering.
        }
        return result;
      };
      wrappedPreview.__arenaEcoOpeningsWrapped = true;
      window.renderGameExportPreview = wrappedPreview;
    }

    const initialFen = typeof window.lastBoardFen === 'string' && window.lastBoardFen ? window.lastBoardFen : START_FEN;
    const initialMoves = Array.isArray(window.lastBoardMoves) ? window.lastBoardMoves : [];
    syncLiveSummary(initialFen, initialMoves);
  }

  const api = Object.freeze({
    START_FEN,
    DEFAULT_BLUNDER_THRESHOLD,
    ECO_BOOK,
    parsePgnMoves,
    extractReplayMoves,
    classifyOpening,
    summarizeBlunders,
    renderSummaryCard,
    syncLiveSummary,
    renderReplaySummaryInto,
    installHooks,
  });

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  }
  if (root && typeof root === 'object') {
    root.ArenaEcoOpenings = api;
  }
  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', installHooks, { once: true });
    } else {
      installHooks();
    }
  }
})(typeof window !== 'undefined' ? window : globalThis);
