/* Issue #660: Client-side Multi-board parallel view (2 or 4 chessboards simultaneously). */
((globalScope) => {
  'use strict';

  const START_FEN = 'rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1';
  const PIECE_UNICODE = Object.freeze({
    K: '♔', Q: '♕', R: '♖', B: '♗', N: '♘', P: '♙',
    k: '♚', q: '♛', r: '♜', b: '♝', n: '♞', p: '♟'
  });
  const PIECE_NAMES = Object.freeze({
    k: 'król', q: 'hetman', r: 'wieża', b: 'goniec', n: 'skoczek', p: 'pionek'
  });
  const STAGE_LABELS = Object.freeze({
    idle: 'Oczekiwanie',
    starting: 'Uruchamianie',
    pairing_select: 'Wybór pary',
    game_prepare: 'Przygotowanie',
    game_resume_prepare: 'Wznawianie',
    game_resumed: 'Wznowiona',
    model_loading: 'Ładowanie modelu',
    model_ready: 'Silnik gotowy',
    game_ready: 'Partia gotowa',
    game_running: 'Na żywo',
    generating: 'Na żywo · ruch',
    retrying: 'Na żywo · ponowienie',
    move_generated: 'Na żywo',
    move_played: 'Na żywo',
    game_finished: 'Zakończona',
    game_failed: 'Błąd partii',
    game_adjudicated: 'Adjudykowana',
    stopped: 'Wstrzymana',
    completed: 'Turniej zakończony',
    error: 'Błąd',
    unavailable: 'Stan niedostępny'
  });
  const TERMINAL_STAGES = new Set([
    'idle', 'completed', 'stopped', 'failed', 'error', 'blocked',
    'game_finished', 'game_failed', 'game_adjudicated', 'unavailable'
  ]);

  const PANEL_ID = 'multi-board-panel';
  const GRID_ID = 'multi-board-grid';
  const STATUS_ID = 'multi-board-status';
  const REFRESH_ID = 'multi-board-refresh';
  const POLL_INTERVAL_MS = 4000;

  let currentMode = 'off';
  let pollTimer = null;
  let refreshInFlight = false;
  let lastLiveState = null;
  let lastRecentGames = [];

  function buildEmptyRows() {
    const rows = [];
    for (let r = 0; r < 8; r += 1) {
      const row = [];
      const rank = 8 - r;
      for (let c = 0; c < 8; c += 1) {
        const file = String.fromCharCode(97 + c);
        const square = file + rank;
        row.push({
          file,
          rank,
          square,
          color: (r + c) % 2 === 1 ? 'dark' : 'light',
          piece: '',
          pieceColor: 'empty',
          symbol: '',
          ariaLabel: 'Puste pole ' + square
        });
      }
      rows.push(row);
    }
    return rows;
  }

  function parseFenToBoardGrid(fen) {
    if (typeof fen !== 'string' || !fen.trim()) {
      return {
        valid: false,
        rows: buildEmptyRows(),
        turn: null,
        fen: '',
        pieceCount: 0,
        ariaLabel: 'Szachownica bez pozycji FEN.'
      };
    }

    const trimmed = fen.trim();
    const parts = trimmed.split(/\s+/);
    const placement = parts[0] || '';
    const turnPart = parts[1] || '';
    const turn = turnPart === 'w' ? 'white' : turnPart === 'b' ? 'black' : null;
    const rankStrings = placement.split('/');
    if (rankStrings.length !== 8) {
      return {
        valid: false,
        rows: buildEmptyRows(),
        turn: null,
        fen: '',
        pieceCount: 0,
        ariaLabel: 'Nieprawidłowa pozycja FEN.'
      };
    }

    const rows = [];
    const whitePieces = [];
    const blackPieces = [];
    let pieceCount = 0;

    for (let r = 0; r < 8; r += 1) {
      const rankStr = rankStrings[r];
      const rank = 8 - r;
      const expanded = [];
      for (let i = 0; i < rankStr.length; i += 1) {
        const ch = rankStr[i];
        if (ch >= '1' && ch <= '8') {
          const emptyCount = Number(ch);
          for (let k = 0; k < emptyCount; k += 1) {
            expanded.push('');
          }
        } else if (Object.prototype.hasOwnProperty.call(PIECE_UNICODE, ch)) {
          expanded.push(ch);
        } else {
          return {
            valid: false,
            rows: buildEmptyRows(),
            turn: null,
            fen: '',
            pieceCount: 0,
            ariaLabel: 'Nieprawidłowa pozycja FEN.'
          };
        }
      }
      if (expanded.length !== 8) {
        return {
          valid: false,
          rows: buildEmptyRows(),
          turn: null,
          fen: '',
          pieceCount: 0,
          ariaLabel: 'Nieprawidłowa pozycja FEN.'
        };
      }

      const row = [];
      for (let c = 0; c < 8; c += 1) {
        const file = String.fromCharCode(97 + c);
        const square = file + rank;
        const piece = expanded[c];
        const sqColor = (r + c) % 2 === 1 ? 'dark' : 'light';
        if (piece) {
          const isWhite = piece === piece.toUpperCase();
          const pieceColor = isWhite ? 'white' : 'black';
          const pieceName = PIECE_NAMES[piece.toLowerCase()];
          const symbol = PIECE_UNICODE[piece];
          pieceCount += 1;
          if (isWhite) whitePieces.push(pieceName + ' ' + square);
          else blackPieces.push(pieceName + ' ' + square);
          row.push({
            file,
            rank,
            square,
            color: sqColor,
            piece,
            pieceColor,
            symbol,
            ariaLabel: (isWhite ? 'Biały ' : 'Czarny ') + pieceName + ' na ' + square
          });
        } else {
          row.push({
            file,
            rank,
            square,
            color: sqColor,
            piece: '',
            pieceColor: 'empty',
            symbol: '',
            ariaLabel: 'Puste pole ' + square
          });
        }
      }
      rows.push(row);
    }

    const ariaLabel =
      'Szachownica z pozycją. Białe: ' +
      (whitePieces.length ? whitePieces.join(', ') : 'brak bierek') +
      '. Czarne: ' +
      (blackPieces.length ? blackPieces.join(', ') : 'brak bierek') +
      '.';

    return {
      valid: true,
      rows,
      turn,
      fen: trimmed,
      pieceCount,
      ariaLabel
    };
  }

  function extractLastMove(item) {
    if (!item || typeof item !== 'object') return null;
    if (typeof item.last_move === 'string' && item.last_move.trim()) {
      return item.last_move.trim();
    }
    if (item.last_move && typeof item.last_move === 'object') {
      const san = typeof item.last_move.san === 'string' ? item.last_move.san.trim() : '';
      const uci = typeof item.last_move.uci === 'string' ? item.last_move.uci.trim() : '';
      if (san && uci && san !== uci) return san + ' (' + uci + ')';
      if (san || uci) return san || uci;
    }
    if (typeof item.proposed_move === 'string' && item.proposed_move.trim()) {
      return item.proposed_move.trim();
    }
    if (Array.isArray(item.moves) && item.moves.length > 0) {
      const last = item.moves[item.moves.length - 1];
      if (typeof last === 'string' && last.trim()) return last.trim();
      if (last && typeof last === 'object') {
        const san = typeof last.san === 'string' ? last.san.trim() : '';
        const uci = typeof last.uci === 'string' ? last.uci.trim() : '';
        if (san && uci && san !== uci) return san + ' (' + uci + ')';
        if (san || uci) return san || uci;
      }
    }
    return null;
  }

  function formatLiveStatus(live) {
    const stage = typeof live.stage === 'string' ? live.stage : '';
    const base = Object.prototype.hasOwnProperty.call(STAGE_LABELS, stage)
      ? STAGE_LABELS[stage]
      : (stage || 'Na żywo');
    if (live.result && live.result !== '*') {
      return base + ' · ' + String(live.result);
    }
    if (!TERMINAL_STAGES.has(stage) && (live.color === 'white' || live.color === 'black')) {
      return base + ' · ' + (live.color === 'white' ? 'ruch białych' : 'ruch czarnych');
    }
    return base;
  }

  function formatRecentStatus(game) {
    const result = game.result ? String(game.result) : '*';
    if (game.is_live || game.game_state === 'active') {
      return 'Na żywo';
    }
    if (game.adjudication_status === 'adjudicated') {
      return 'Adjudykowana · ' + result;
    }
    if (game.adjudication_status === 'unresolved' || game.failure_reason) {
      return 'Nierozstrzygnięta · ' + result;
    }
    return result !== '*' ? 'Zakończona · ' + result : 'Zapisana';
  }

  function normalizeGameId(value) {
    if (value === null || value === undefined || value === '') return null;
    const str = String(value).trim();
    return str ? str : null;
  }

  function hasLiveGameData(liveState) {
    if (!liveState || typeof liveState !== 'object') return false;
    if (liveState.pairing_id != null || liveState.game_id != null || liveState.id != null) {
      return true;
    }
    if (liveState.white && liveState.black) return true;
    if (
      typeof liveState.fen === 'string' &&
      liveState.fen.trim() &&
      liveState.stage !== 'idle' &&
      liveState.stage !== 'unavailable'
    ) {
      return true;
    }
    return false;
  }

  function buildNormalizedLiveGame(liveState, fallbackIdx) {
    const gameId = normalizeGameId(liveState.game_id ?? liveState.id);
    const pairingId = normalizeGameId(liveState.pairing_id);
    const stage = typeof liveState.stage === 'string' ? liveState.stage : '';
    const moveCount = Array.isArray(liveState.moves)
      ? liveState.moves.length
      : (Number.isFinite(Number(liveState.move_count)) ? Number(liveState.move_count) : 0);
    const fen = typeof liveState.fen === 'string' && liveState.fen.trim()
      ? liveState.fen.trim()
      : START_FEN;

    return {
      id: gameId !== null ? gameId : (pairingId !== null ? 'pairing-' + pairingId : 'live-' + fallbackIdx),
      gameId,
      pairingId,
      tournamentId: normalizeGameId(liveState.tournament_id),
      isLive: !TERMINAL_STAGES.has(stage) || liveState.game_state === 'active' || fallbackIdx === 0,
      white: String(liveState.white || liveState.white_model || 'Białe'),
      black: String(liveState.black || liveState.black_model || 'Czarne'),
      fen,
      status: formatLiveStatus(liveState),
      stage,
      result: String(liveState.result || '*'),
      moveCount: Math.max(0, moveCount),
      lastMove: extractLastMove(liveState),
      turn: liveState.color === 'white' || liveState.color === 'black' ? liveState.color : null,
      activeModel: liveState.model ? String(liveState.model) : null,
      startedAt: liveState.started_at ? String(liveState.started_at) : null,
      pgnUrl: gameId !== null ? '/api/games/' + encodeURIComponent(gameId) + '/pgn' : null
    };
  }

  function buildNormalizedRecentGame(game, fallbackIdx) {
    const gameId = normalizeGameId(game.id ?? game.game_id);
    const pairingId = normalizeGameId(game.pairing_id);
    const rawMoves = game.move_count ?? game.moves;
    const moveCount = Array.isArray(rawMoves)
      ? rawMoves.length
      : (Number.isFinite(Number(rawMoves)) ? Number(rawMoves) : 0);
    const fen = typeof game.fen === 'string' && game.fen.trim()
      ? game.fen.trim()
      : (typeof game.failure_fen === 'string' && game.failure_fen.trim() ? game.failure_fen.trim() : '');

    return {
      id: gameId !== null ? gameId : (pairingId !== null ? 'pairing-' + pairingId : 'recent-' + fallbackIdx),
      gameId,
      pairingId,
      tournamentId: normalizeGameId(game.tournament_id),
      isLive: Boolean(game.is_live || game.game_state === 'active'),
      white: String(game.white_model || game.white || 'Białe'),
      black: String(game.black_model || game.black || 'Czarne'),
      fen,
      status: formatRecentStatus(game),
      stage: typeof game.stage === 'string' ? game.stage : '',
      result: String(game.result || '*'),
      moveCount: Math.max(0, moveCount),
      lastMove: extractLastMove(game),
      turn: null,
      activeModel: null,
      startedAt: game.started_at ? String(game.started_at) : null,
      pgnUrl: typeof game.pgn_url === 'string' && game.pgn_url.startsWith('/api/games/')
        ? game.pgn_url
        : (gameId !== null ? '/api/games/' + encodeURIComponent(gameId) + '/pgn' : null)
    };
  }

  function selectMultiBoardGames(liveState, recentGames, maxSlots) {
    const parsedLimit = Number(maxSlots);
    if (parsedLimit === 0) return [];
    const limit = Number.isFinite(parsedLimit) && parsedLimit > 0
      ? Math.min(4, Math.max(1, Math.floor(parsedLimit)))
      : 2;

    const selected = [];
    const seenGameIds = new Set();
    const seenLivePairingIds = new Set();
    const seenPairingIds = new Set();

    function tryAdd(entry, fromLive) {
      if (selected.length >= limit) return false;
      if (entry.gameId !== null && seenGameIds.has(entry.gameId)) return false;
      if (entry.pairingId !== null) {
        if (seenLivePairingIds.has(entry.pairingId)) return false;
        if (entry.gameId === null && seenPairingIds.has(entry.pairingId)) return false;
      }
      if (entry.gameId !== null) seenGameIds.add(entry.gameId);
      if (entry.pairingId !== null) {
        seenPairingIds.add(entry.pairingId);
        if (fromLive) seenLivePairingIds.add(entry.pairingId);
      }
      selected.push(entry);
      return true;
    }

    if (hasLiveGameData(liveState)) {
      tryAdd(buildNormalizedLiveGame(liveState, 0), true);
    }

    if (liveState && Array.isArray(liveState.active_games)) {
      for (let i = 0; i < liveState.active_games.length && selected.length < limit; i += 1) {
        const extra = liveState.active_games[i];
        if (hasLiveGameData(extra)) {
          tryAdd(buildNormalizedLiveGame(extra, i + 1), true);
        }
      }
    }

    if (Array.isArray(recentGames)) {
      for (let i = 0; i < recentGames.length && selected.length < limit; i += 1) {
        const candidate = recentGames[i];
        if (!candidate || typeof candidate !== 'object') continue;
        tryAdd(buildNormalizedRecentGame(candidate, i), false);
      }
    }

    return selected;
  }

  function renderMultiBoardGrid(container, games, options = {}) {
    if (!container) return 0;
    const doc = options.document || container.ownerDocument || (typeof document !== 'undefined' ? document : null);
    if (!doc) return 0;

    const slots = Number(options.slots) === 4 ? 4 : 2;
    const onOpenGame = typeof options.onOpenGame === 'function' ? options.onOpenGame : openGame;

    if (typeof container.replaceChildren === 'function') {
      container.replaceChildren();
    } else {
      container.textContent = '';
    }

    container.setAttribute('data-slots', String(slots));
    if (container.classList) {
      container.classList.add('multi-board-grid');
      container.classList.remove('multi-board-grid--2', 'multi-board-grid--4');
      container.classList.add('multi-board-grid--' + slots);
    }

    const list = Array.isArray(games) ? games.slice(0, slots) : [];
    if (!list.length) {
      const empty = doc.createElement('p');
      empty.className = 'multi-board-empty notice';
      empty.setAttribute('role', 'status');
      empty.textContent = 'Brak aktywnych lub zapisanych partii do wyświetlenia.';
      container.appendChild(empty);
      return 0;
    }

    for (let idx = 0; idx < list.length; idx += 1) {
      const game = list[idx];
      const card = doc.createElement('article');
      card.className = 'multi-board-card' + (game.isLive ? ' multi-board-card--live' : '');
      card.setAttribute('data-slot-index', String(idx));
      card.setAttribute('data-game-id', String(game.id ?? idx));

      const header = doc.createElement('div');
      header.className = 'multi-board-card__header';

      const badge = doc.createElement('span');
      badge.className = 'multi-board-badge' + (game.isLive ? ' multi-board-badge--live' : '');
      badge.textContent = game.isLive
        ? 'NA ŻYWO'
        : (game.gameId !== null ? 'Partia #' + game.gameId : 'Slot #' + (idx + 1));

      const status = doc.createElement('span');
      status.className = 'multi-board-status';
      status.textContent = String(game.status || game.result || '—');

      header.appendChild(badge);
      header.appendChild(status);
      card.appendChild(header);

      const matchup = doc.createElement('h4');
      matchup.className = 'multi-board-matchup';
      const whiteName = String(game.white || 'Białe');
      const blackName = String(game.black || 'Czarne');
      matchup.textContent = whiteName + ' vs ' + blackName;
      card.appendChild(matchup);

      const blackRow = doc.createElement('div');
      blackRow.className = 'multi-board-player multi-board-player--black';
      const blackTag = doc.createElement('span');
      blackTag.className = 'multi-board-player__side';
      blackTag.textContent = 'Czarne:';
      const blackVal = doc.createElement('span');
      blackVal.className = 'multi-board-player__name';
      blackVal.textContent = blackName;
      blackRow.appendChild(blackTag);
      blackRow.appendChild(blackVal);
      card.appendChild(blackRow);

      const parsed = parseFenToBoardGrid(game.fen);
      const boardWrap = doc.createElement('div');
      boardWrap.className = 'multi-board-board-wrap';

      const boardEl = doc.createElement('div');
      boardEl.className = 'multi-board-chessboard';
      boardEl.setAttribute('role', 'img');
      boardEl.setAttribute('aria-label', parsed.ariaLabel);
      boardEl.setAttribute('data-fen-valid', parsed.valid ? 'true' : 'false');

      for (let r = 0; r < 8; r += 1) {
        const row = parsed.rows[r];
        for (let c = 0; c < 8; c += 1) {
          const cell = row[c];
          const sq = doc.createElement('div');
          sq.className = 'multi-board-sq multi-board-sq--' + cell.color;
          sq.setAttribute('data-square', cell.square);
          sq.setAttribute('data-piece-color', cell.pieceColor);
          if (cell.symbol) {
            const pieceEl = doc.createElement('span');
            pieceEl.className = 'multi-board-piece';
            pieceEl.setAttribute('aria-hidden', 'true');
            pieceEl.textContent = cell.symbol;
            sq.appendChild(pieceEl);
          }
          boardEl.appendChild(sq);
        }
      }
      boardWrap.appendChild(boardEl);

      if (!parsed.valid) {
        const noFen = doc.createElement('div');
        noFen.className = 'multi-board-no-fen';
        noFen.textContent = 'Brak zapisanej pozycji FEN — otwórz podgląd PGN.';
        boardWrap.appendChild(noFen);
      }
      card.appendChild(boardWrap);

      const whiteRow = doc.createElement('div');
      whiteRow.className = 'multi-board-player multi-board-player--white';
      const whiteTag = doc.createElement('span');
      whiteTag.className = 'multi-board-player__side';
      whiteTag.textContent = 'Białe:';
      const whiteVal = doc.createElement('span');
      whiteVal.className = 'multi-board-player__name';
      whiteVal.textContent = whiteName;
      whiteRow.appendChild(whiteTag);
      whiteRow.appendChild(whiteVal);
      card.appendChild(whiteRow);

      const meta = doc.createElement('div');
      meta.className = 'multi-board-meta';

      const movesItem = doc.createElement('span');
      movesItem.className = 'multi-board-meta__item';
      const moveCountVal = Number.isFinite(Number(game.moveCount)) ? Number(game.moveCount) : 0;
      movesItem.textContent = 'Ruchy: ' + moveCountVal;

      const resultItem = doc.createElement('span');
      resultItem.className = 'multi-board-meta__item';
      resultItem.textContent = 'Wynik: ' + String(game.result || '*');

      const lastMoveItem = doc.createElement('span');
      lastMoveItem.className = 'multi-board-meta__item multi-board-meta__last-move';
      lastMoveItem.textContent = 'Ostatni ruch: ' + (game.lastMove ? String(game.lastMove) : 'brak');

      meta.appendChild(movesItem);
      meta.appendChild(resultItem);
      meta.appendChild(lastMoveItem);
      card.appendChild(meta);

      const actions = doc.createElement('div');
      actions.className = 'multi-board-card__actions';
      const openBtn = doc.createElement('button');
      openBtn.type = 'button';
      openBtn.className = 'secondary multi-board-open-btn';
      openBtn.textContent = game.isLive ? 'Pełny podgląd na żywo' : 'Otwórz podgląd / powtórkę';
      openBtn.setAttribute(
        'aria-label',
        (game.isLive ? 'Pełny podgląd partii na żywo: ' : 'Otwórz podgląd i powtórkę partii: ') +
          whiteName + ' kontra ' + blackName
      );
      openBtn.addEventListener('click', () => {
        onOpenGame(game);
      });
      actions.appendChild(openBtn);
      card.appendChild(actions);

      container.appendChild(card);
    }

    return list.length;
  }

  function setStatusText(text) {
    if (typeof document === 'undefined') return;
    const node = document.getElementById(STATUS_ID);
    if (node && node.textContent !== text) {
      node.textContent = text;
    }
  }

  function syncModeUi() {
    if (typeof document === 'undefined') return;
    const panel = document.getElementById(PANEL_ID);
    if (panel) {
      panel.hidden = currentMode === 'off';
    }
    const body = document.body;
    if (body) {
      if (currentMode === 'off') {
        body.classList?.remove('multi-board-active');
        if (body.dataset) delete body.dataset.multiBoardMode;
        else body.removeAttribute?.('data-multi-board-mode');
      } else {
        body.classList?.add('multi-board-active');
        if (body.dataset) body.dataset.multiBoardMode = currentMode;
        else body.setAttribute?.('data-multi-board-mode', currentMode);
      }
    }
    const buttons = document.querySelectorAll ? document.querySelectorAll('[data-multi-board-mode]') : [];
    for (let i = 0; i < buttons.length; i += 1) {
      const btn = buttons[i];
      const btnMode = btn.dataset ? btn.dataset.multiBoardMode : btn.getAttribute?.('data-multi-board-mode');
      const isSelected = btnMode === currentMode;
      if (btn.id !== 'multi-board-close') {
        btn.setAttribute('aria-pressed', isSelected ? 'true' : 'false');
        if (btn.classList) {
          if (isSelected) btn.classList.add('multi-board-btn--active');
          else btn.classList.remove('multi-board-btn--active');
        }
      }
    }
  }

  function stopPolling() {
    if (pollTimer !== null) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
  }

  function startPolling() {
    stopPolling();
    if (typeof setInterval !== 'function') return;
    pollTimer = setInterval(() => {
      if (currentMode === 'off') return;
      if (typeof document !== 'undefined') {
        if (document.hidden) return;
        const liveView = document.getElementById('view-live');
        if (liveView && liveView.hidden) return;
      }
      refresh();
    }, POLL_INTERVAL_MS);
  }

  async function fetchReadOnlyJson(url) {
    const fetchFn = globalScope && typeof globalScope.fetch === 'function'
      ? globalScope.fetch
      : (typeof fetch === 'function' ? fetch : null);
    if (!fetchFn) {
      throw new Error('fetch niedostępny');
    }
    const response = await fetchFn(url, { cache: 'no-store' });
    if (!response || !response.ok) {
      throw new Error(url + ' HTTP ' + (response ? response.status : 'error'));
    }
    return response.json();
  }

  async function refresh() {
    if (currentMode === 'off' || refreshInFlight) return null;
    if (typeof document === 'undefined') return null;
    const gridEl = document.getElementById(GRID_ID);
    if (!gridEl) return null;

    refreshInFlight = true;
    const slots = currentMode === '4' ? 4 : 2;
    try {
      const results = await Promise.allSettled([
        fetchReadOnlyJson('/api/live'),
        fetchReadOnlyJson('/api/games')
      ]);
      const liveOk = results[0].status === 'fulfilled';
      const gamesOk = results[1].status === 'fulfilled';

      if (liveOk && results[0].value && typeof results[0].value === 'object') {
        lastLiveState = results[0].value;
      }
      if (gamesOk && Array.isArray(results[1].value)) {
        lastRecentGames = results[1].value;
      }

      if (!liveOk && !gamesOk) {
        setStatusText('Błąd sieci podczas odczytu /api/live oraz /api/games — ponowię automatycznie.');
        if (!lastLiveState && !lastRecentGames.length) {
          renderMultiBoardGrid(gridEl, [], { slots, onOpenGame: openGame });
        }
        return null;
      }

      const selected = selectMultiBoardGames(
        liveOk ? lastLiveState : null,
        gamesOk ? lastRecentGames : [],
        slots
      );
      const rendered = renderMultiBoardGrid(gridEl, selected, { slots, onOpenGame: openGame });
      const nowStr = new Date().toLocaleTimeString('pl-PL');
      if (!liveOk) {
        setStatusText('Błąd odczytu /api/live · wyświetlono ' + rendered + ' z ' + slots + ' zapisanych partii (' + nowStr + ').');
      } else if (!gamesOk) {
        setStatusText('Błąd odczytu /api/games · wyświetlono ' + rendered + ' z ' + slots + ' plansz (' + nowStr + ').');
      } else {
        setStatusText('Wyświetlono ' + rendered + ' z ' + slots + ' szachownic · odświeżono ' + nowStr + '.');
      }
      return selected;
    } catch (_err) {
      setStatusText('Błąd odświeżania widoku Multi-board — panel główny działa bez zakłóceń.');
      return null;
    } finally {
      refreshInFlight = false;
    }
  }

  function openGame(game) {
    if (!game || typeof document === 'undefined') return false;
    if (game.isLive) {
      setMode('off');
      const board = document.getElementById('board');
      if (board && typeof board.scrollIntoView === 'function') {
        board.scrollIntoView({ behavior: 'smooth', block: 'center' });
      }
      return 'live';
    }
    if (game.gameId !== null && game.gameId !== undefined) {
      if (globalScope && typeof globalScope.arenaRevealTarget === 'function') {
        globalScope.arenaRevealTarget('game-export-preview');
      }
      const host = document.getElementById('game-export-preview');
      if (globalScope && typeof globalScope.openGameExportPreview === 'function') {
        globalScope.openGameExportPreview(game.gameId, host);
      }
      if (host && typeof host.scrollIntoView === 'function') {
        host.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
      }
      return 'history';
    }
    return false;
  }

  function getMode() {
    return currentMode;
  }

  function setMode(nextMode) {
    const normalized = String(nextMode) === '4' ? '4' : String(nextMode) === '2' ? '2' : 'off';
    currentMode = normalized;
    syncModeUi();
    if (currentMode === 'off') {
      stopPolling();
    } else {
      setStatusText('Wczytuję ' + currentMode + ' szachownice…');
      refresh();
      startPolling();
    }
    return currentMode;
  }

  function reset() {
    lastLiveState = null;
    lastRecentGames = [];
    return setMode('off');
  }

  function handleDocumentClick(event) {
    const target = event?.target;
    if (!target) return;
    const modeBtn = target.closest
      ? target.closest('[data-multi-board-mode]')
      : (target.dataset && target.dataset.multiBoardMode ? target : null);
    if (modeBtn) {
      event.preventDefault?.();
      const chosen = modeBtn.dataset
        ? modeBtn.dataset.multiBoardMode
        : modeBtn.getAttribute?.('data-multi-board-mode');
      setMode(chosen);
      return;
    }
    const refreshBtn = target.closest
      ? target.closest('#' + REFRESH_ID)
      : (target.id === REFRESH_ID ? target : null);
    if (refreshBtn) {
      event.preventDefault?.();
      refresh();
    }
  }

  function initFromQuery() {
    try {
      const search = globalScope && globalScope.location && globalScope.location.search
        ? globalScope.location.search
        : '';
      if (!search || typeof URLSearchParams !== 'function') return;
      const params = new URLSearchParams(search);
      const requested = params.get('multiboard');
      if (requested === '2' || requested === '4') {
        setMode(requested);
      }
    } catch (_err) {
      // Ignore malformed query strings.
    }
  }

  if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
    document.addEventListener('click', handleDocumentClick);
    syncModeUi();
    initFromQuery();
  }

  const api = Object.freeze({
    START_FEN,
    PIECE_UNICODE,
    PIECE_NAMES,
    selectMultiBoardGames,
    parseFenToBoardGrid,
    renderMultiBoardGrid,
    getMode,
    setMode,
    refresh,
    openGame,
    reset
  });

  if (globalScope) {
    globalScope.ArenaMultiBoard = api;
  }
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  }
})(typeof window !== 'undefined' ? window : globalThis);
