/* Issue #684: Board keyboard shortcuts, orientation flip and quick FEN/PGN copy. */
(function (root) {
  'use strict';

  const START_FEN = 'rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1';
  const BOARD_ID = 'board';
  const FLIP_CLASS = 'board-flipped';
  const FLIP_BTN_ID = 'board-flip-btn';
  const COPY_FEN_BTN_ID = 'board-copy-fen-btn';
  const COPY_PGN_BTN_ID = 'board-copy-pgn-btn';
  const HELP_BTN_ID = 'board-shortcuts-help-btn';
  const HELP_CARD_ID = 'board-shortcuts-help';
  const HELP_CLOSE_BTN_ID = 'board-shortcuts-help-close';
  const STATUS_ID = 'board-shortcuts-status';

  const VALID_RESULTS = new Set(['1-0', '0-1', '1/2-1/2', '*']);
  const EDITABLE_TAGS = new Set(['INPUT', 'TEXTAREA', 'SELECT']);

  let liveFen = '';
  let liveMoves = [];
  let liveMeta = {};
  let customReplayController = null;
  let listenersInstalled = false;

  /**
   * Returns true when keyboard focus is inside a form control or contenteditable
   * host so board shortcuts never interfere with text entry or selection.
   */
  function isEditableTarget(target) {
    if (!target || typeof target !== 'object') return false;
    const tag = typeof target.tagName === 'string' ? target.tagName.toUpperCase() : '';
    if (EDITABLE_TAGS.has(tag)) return true;
    if (target.isContentEditable === true) return true;

    let node = target;
    for (let depth = 0; node && depth < 16; depth += 1) {
      if (node.isContentEditable === true) return true;
      if (typeof node.getAttribute === 'function') {
        const ce = node.getAttribute('contenteditable');
        if (ce !== null && ce !== undefined) {
          const normalized = String(ce).trim().toLowerCase();
          if (normalized === 'false') return false;
          if (normalized === '' || normalized === 'true' || normalized === 'plaintext-only') {
            return true;
          }
        }
      }
      node = node.parentElement || null;
    }
    return false;
  }

  function isTablistTarget(target) {
    if (!target || typeof target !== 'object') return false;
    if (typeof target.getAttribute === 'function' && target.getAttribute('role') === 'tab') {
      return true;
    }
    if (typeof target.closest === 'function') {
      return Boolean(target.closest('[role="tablist"]'));
    }
    return false;
  }

  function sanitizePgnHeaderValue(value, fallback) {
    const raw = value === null || value === undefined ? '' : String(value);
    const cleaned = raw
      .replace(/[\x00-\x1f\x7f]+/g, ' ')
      .replace(/\s+/g, ' ')
      .trim();
    const chosen = cleaned || fallback;
    return chosen.replace(/\\/g, '\\\\').replace(/"/g, '\\"');
  }

  function sanitizePgnDate(value) {
    if (typeof value !== 'string') return '????.??.??';
    const trimmed = value.trim();
    if (/^\d{4}[-.]\d{2}[-.]\d{2}$/.test(trimmed)) {
      return trimmed.replace(/-/g, '.');
    }
    if (/^(?:\d{4}|\?\?\?\?)\.(?:\d{2}|\?\?)\.(?:\d{2}|\?\?)$/.test(trimmed)) {
      return trimmed;
    }
    return '????.??.??';
  }

  function sanitizePgnResult(value) {
    if (typeof value !== 'string') return '*';
    const trimmed = value.trim();
    return VALID_RESULTS.has(trimmed) ? trimmed : '*';
  }

  function sanitizeMoveToken(raw) {
    if (typeof raw !== 'string') return '';
    const cleaned = raw
      .replace(/[\x00-\x1f\x7f\[\]{};"()<>]/g, ' ')
      .trim();
    if (!cleaned) return '';
    const first = cleaned.split(/\s+/)[0];
    return first || '';
  }

  function isLikelyFen(fen) {
    if (typeof fen !== 'string') return false;
    const trimmed = fen.trim();
    if (!trimmed) return false;
    const parts = trimmed.split(/\s+/);
    if (!parts[0]) return false;
    const ranks = parts[0].split('/');
    return ranks.length === 8;
  }

  function parseStartPlyFromFen(fen) {
    if (!isLikelyFen(fen)) return 1;
    const parts = fen.trim().split(/\s+/);
    const side = parts[1] === 'b' ? 'b' : 'w';
    const fullmove = /^\d+$/.test(parts[5] || '') ? Math.max(1, Number(parts[5])) : 1;
    return (fullmove - 1) * 2 + (side === 'b' ? 2 : 1);
  }

  /**
   * Deterministically builds safe PGN text from an array of moves (strings or
   * move objects with `san`/`uci`) and optional metadata headers.
   */
  function formatMovesAsPgn(moves, meta) {
    const info = meta && typeof meta === 'object' ? meta : {};
    const eventTag = sanitizePgnHeaderValue(info.event, 'AI Chess Arena');
    const siteTag = sanitizePgnHeaderValue(info.site, 'Local');
    const dateTag = sanitizePgnDate(info.date);
    const roundTag = sanitizePgnHeaderValue(info.round, '-');
    const whiteTag = sanitizePgnHeaderValue(info.white, 'White');
    const blackTag = sanitizePgnHeaderValue(info.black, 'Black');
    const resultTag = sanitizePgnResult(info.result);

    const headers = [
      '[Event "' + eventTag + '"]',
      '[Site "' + siteTag + '"]',
      '[Date "' + dateTag + '"]',
      '[Round "' + roundTag + '"]',
      '[White "' + whiteTag + '"]',
      '[Black "' + blackTag + '"]',
      '[Result "' + resultTag + '"]',
    ];

    if (typeof info.variant === 'string' && info.variant.trim()) {
      headers.push('[Variant "' + sanitizePgnHeaderValue(info.variant, '') + '"]');
    }

    const startFen = typeof info.startFen === 'string' ? info.startFen.trim() : '';
    const hasCustomStartFen =
      Boolean(startFen) && isLikelyFen(startFen) && startFen !== START_FEN;
    if (hasCustomStartFen) {
      headers.push('[SetUp "1"]');
      headers.push('[FEN "' + sanitizePgnHeaderValue(startFen, START_FEN) + '"]');
    }

    const list = Array.isArray(moves) ? moves : [];
    const tokens = [];
    let ply = hasCustomStartFen ? parseStartPlyFromFen(startFen) : 1;
    let firstEmitted = false;

    for (let i = 0; i < list.length; i += 1) {
      const entry = list[i];
      let moveText = '';
      if (typeof entry === 'string') {
        moveText = sanitizeMoveToken(entry);
      } else if (entry && typeof entry === 'object') {
        moveText = sanitizeMoveToken(entry.san || entry.move || entry.uci || '');
        if (!firstEmitted && !hasCustomStartFen) {
          if (typeof entry.ply === 'number' && Number.isInteger(entry.ply) && entry.ply >= 1) {
            ply = entry.ply;
          } else if (entry.color === 'black') {
            ply = 2;
          }
        }
      }
      if (!moveText) continue;

      const moveNumber = Math.floor((ply + 1) / 2);
      const isWhite = ply % 2 === 1;
      if (isWhite) {
        tokens.push(moveNumber + '. ' + moveText);
      } else if (!firstEmitted) {
        tokens.push(moveNumber + '... ' + moveText);
      } else {
        tokens.push(moveText);
      }
      firstEmitted = true;
      ply += 1;
    }

    tokens.push(resultTag);
    return headers.join('\n') + '\n\n' + tokens.join(' ');
  }

  function getElement(id) {
    return typeof document !== 'undefined' && typeof document.getElementById === 'function'
      ? document.getElementById(id)
      : null;
  }

  function announceStatus(message) {
    const statusEl = getElement(STATUS_ID);
    if (statusEl) {
      statusEl.textContent = typeof message === 'string' ? message : '';
    }
  }

  function syncFlipButton(flipped) {
    const btn = getElement(FLIP_BTN_ID);
    if (btn && typeof btn.setAttribute === 'function') {
      btn.setAttribute('aria-pressed', flipped ? 'true' : 'false');
    }
  }

  /**
   * Toggles the `board-flipped` class on the board element (rotating the board
   * 180 deg in CSS while counter-rotating pieces upright) and syncs aria-pressed.
   */
  function toggleBoardFlip(boardEl, forceState) {
    const target = boardEl || getElement(BOARD_ID);
    if (!target || !target.classList) return false;
    const current = Boolean(target.classList.contains(FLIP_CLASS));
    const nextFlipped = typeof forceState === 'boolean' ? forceState : !current;

    if (nextFlipped) {
      target.classList.add(FLIP_CLASS);
    } else {
      target.classList.remove(FLIP_CLASS);
    }

    if (target.dataset) {
      target.dataset.boardFlipped = nextFlipped ? 'true' : 'false';
    } else if (typeof target.setAttribute === 'function') {
      target.setAttribute('data-board-flipped', nextFlipped ? 'true' : 'false');
    }

    syncFlipButton(nextFlipped);
    return nextFlipped;
  }

  function isBoardFlipped(boardEl) {
    const target = boardEl || getElement(BOARD_ID);
    return Boolean(target && target.classList && target.classList.contains(FLIP_CLASS));
  }

  function isBoardVisible(boardEl) {
    const target = boardEl || getElement(BOARD_ID);
    if (!target) return false;
    if (target.hidden) return false;
    if (typeof target.closest === 'function' && target.closest('[hidden]')) {
      return false;
    }
    return true;
  }

  function isHelpOpen() {
    const card = getElement(HELP_CARD_ID);
    return Boolean(card && !card.hidden);
  }

  function syncHelpUi(open) {
    const card = getElement(HELP_CARD_ID);
    if (card) {
      card.hidden = !open;
    }
    const btn = getElement(HELP_BTN_ID);
    if (btn && typeof btn.setAttribute === 'function') {
      btn.setAttribute('aria-expanded', open ? 'true' : 'false');
    }
  }

  function openHelpCard() {
    const card = getElement(HELP_CARD_ID);
    if (!card) return false;
    syncHelpUi(true);
    return true;
  }

  function closeHelpCard(options) {
    const opts = options && typeof options === 'object' ? options : {};
    const wasOpen = isHelpOpen();
    syncHelpUi(false);
    if (wasOpen && opts.restoreFocus) {
      const btn = getElement(HELP_BTN_ID);
      if (btn && typeof btn.focus === 'function') {
        btn.focus({ preventScroll: true });
      }
    }
    return false;
  }

  function toggleHelpCard() {
    return isHelpOpen() ? closeHelpCard({ restoreFocus: true }) : openHelpCard();
  }

  function parseMovesFromDom() {
    const movesEl = getElement('moves');
    if (!movesEl) return [];
    const text = typeof movesEl.textContent === 'string' ? movesEl.textContent.trim() : '';
    if (!text || text === 'Brak ruchów.') return [];
    const lines = text.split(/\r?\n/);
    const parsed = [];
    for (let i = 0; i < lines.length; i += 1) {
      const line = lines[i].trim();
      if (!line) continue;
      const match = /^(?:\d+\.\s*)?([^\s(]+)/.exec(line);
      if (match && match[1]) {
        parsed.push({ san: match[1], ply: parsed.length + 1 });
      }
    }
    return parsed;
  }

  function stripSideLabel(text, fallback) {
    if (typeof text !== 'string') return fallback;
    const cleaned = text.replace(/\s*·\s*(białe|czarne)\s*$/i, '').trim();
    return cleaned || fallback;
  }

  function getCurrentFen() {
    if (isLikelyFen(liveFen)) return liveFen;
    if (root && typeof root.lastBoardFen === 'string' && isLikelyFen(root.lastBoardFen)) {
      return root.lastBoardFen.trim();
    }
    const liveFenEl = getElement('live-fen');
    if (liveFenEl && typeof liveFenEl.textContent === 'string' && isLikelyFen(liveFenEl.textContent)) {
      return liveFenEl.textContent.trim();
    }
    return START_FEN;
  }

  function getCurrentMoves() {
    if (Array.isArray(liveMoves) && liveMoves.length > 0) {
      return liveMoves.slice();
    }
    if (root && Array.isArray(root.lastBoardMoves) && root.lastBoardMoves.length > 0) {
      return root.lastBoardMoves.slice();
    }
    return parseMovesFromDom();
  }

  function getCurrentMeta() {
    const whiteEl = getElement('white');
    const blackEl = getElement('black');
    const statusEl = getElement('status');
    let result = liveMeta.result || '*';
    if (result === '*' && statusEl && typeof statusEl.textContent === 'string') {
      const m = /\b(1-0|0-1|1\/2-1\/2)\b/.exec(statusEl.textContent);
      if (m) result = m[1];
    }
    return {
      event: liveMeta.event || 'AI Chess Arena',
      site: liveMeta.site || 'Local',
      date: liveMeta.date || '????.??.??',
      round: liveMeta.round || '-',
      white: liveMeta.white || stripSideLabel(whiteEl && whiteEl.textContent, 'White'),
      black: liveMeta.black || stripSideLabel(blackEl && blackEl.textContent, 'Black'),
      result,
    };
  }

  function setLiveSnapshot(snapshot) {
    if (!snapshot || typeof snapshot !== 'object') return;
    if (typeof snapshot.fen === 'string' && isLikelyFen(snapshot.fen)) {
      liveFen = snapshot.fen.trim();
    }
    if (Array.isArray(snapshot.moves)) {
      liveMoves = snapshot.moves.slice();
    }
    if (snapshot.meta && typeof snapshot.meta === 'object') {
      liveMeta = Object.assign({}, liveMeta, snapshot.meta);
    }
  }

  async function copyText(text) {
    const payload = typeof text === 'string' ? text : String(text || '');
    const nav = typeof navigator !== 'undefined' ? navigator : (root && root.navigator);

    if (nav && nav.clipboard && typeof nav.clipboard.writeText === 'function') {
      try {
        await nav.clipboard.writeText(payload);
        return { ok: true, method: 'clipboard' };
      } catch (_err) {
        // Fall through to legacy execCommand fallback.
      }
    }

    if (
      typeof document !== 'undefined' &&
      document.body &&
      typeof document.createElement === 'function' &&
      typeof document.execCommand === 'function'
    ) {
      const textarea = document.createElement('textarea');
      textarea.value = payload;
      textarea.setAttribute('readonly', '');
      textarea.setAttribute('aria-hidden', 'true');
      if (textarea.style) {
        textarea.style.position = 'fixed';
        textarea.style.top = '-9999px';
        textarea.style.left = '-9999px';
        textarea.style.opacity = '0';
      }
      document.body.appendChild(textarea);
      try {
        if (typeof textarea.select === 'function') textarea.select();
        if (typeof textarea.setSelectionRange === 'function') {
          textarea.setSelectionRange(0, payload.length);
        }
        const ok = Boolean(document.execCommand('copy'));
        return { ok, method: ok ? 'execCommand' : 'none' };
      } catch (_err) {
        return { ok: false, method: 'none' };
      } finally {
        if (typeof textarea.remove === 'function') {
          textarea.remove();
        } else if (textarea.parentNode && typeof textarea.parentNode.removeChild === 'function') {
          textarea.parentNode.removeChild(textarea);
        }
      }
    }

    return { ok: false, method: 'none' };
  }

  async function copyCurrentFen() {
    const fen = getCurrentFen();
    const res = await copyText(fen);
    announceStatus(
      res.ok
        ? 'Skopiowano FEN bieżącej pozycji.'
        : 'Nie udało się skopiować FEN — schowek niedostępny.'
    );
    return { ok: res.ok, method: res.method, text: fen };
  }

  async function copyCurrentPgn() {
    const pgn = formatMovesAsPgn(getCurrentMoves(), getCurrentMeta());
    const res = await copyText(pgn);
    announceStatus(
      res.ok
        ? 'Skopiowano PGN bieżącej partii.'
        : 'Nie udało się skopiować PGN — schowek niedostępny.'
    );
    return { ok: res.ok, method: res.method, text: pgn };
  }

  function registerReplayController(controller) {
    customReplayController = controller && typeof controller === 'object' ? controller : null;
  }

  function unregisterReplayController(controller) {
    if (!controller || customReplayController === controller) {
      customReplayController = null;
    }
  }

  function getActiveReplayController() {
    const candidates = [
      customReplayController,
      root && root.ArenaReplayPlayer,
      root && root.ArenaGameReplay,
      root && root.ArenaReplay,
      root && root.arenaReplayController,
    ];
    for (let i = 0; i < candidates.length; i += 1) {
      let ctrl = candidates[i];
      if (!ctrl || typeof ctrl !== 'object') continue;
      if (typeof ctrl.getActiveController === 'function') {
        try {
          ctrl = ctrl.getActiveController();
        } catch (_err) {
          ctrl = null;
        }
      } else if (ctrl.activeController && typeof ctrl.activeController === 'object') {
        ctrl = ctrl.activeController;
      }
      if (!ctrl || typeof ctrl !== 'object') continue;
      if (typeof ctrl.isActive === 'function') {
        try {
          if (!ctrl.isActive()) continue;
        } catch (_err) {
          continue;
        }
      }
      return ctrl;
    }
    return null;
  }

  function delegateReplayKey(key) {
    const actionMap = {
      ArrowLeft: ['prev', 'stepPrev', 'stepBack', 'stepBackward', 'previous'],
      ArrowRight: ['next', 'stepNext', 'stepForward'],
      Home: ['first', 'goFirst', 'goToStart', 'goStart', 'start'],
      End: ['last', 'goLast', 'goToEnd', 'goEnd', 'end'],
    };
    const methodNames = actionMap[key];
    if (!methodNames) return false;

    const ctrl = getActiveReplayController();
    if (ctrl) {
      for (let i = 0; i < methodNames.length; i += 1) {
        const name = methodNames[i];
        if (typeof ctrl[name] === 'function') {
          const out = ctrl[name]();
          return out !== false;
        }
      }
      if (typeof ctrl.handleKey === 'function') {
        return Boolean(ctrl.handleKey(key));
      }
    }

    if (typeof document !== 'undefined' && typeof document.querySelector === 'function') {
      const domAction = { ArrowLeft: 'prev', ArrowRight: 'next', Home: 'first', End: 'last' }[key];
      const host = document.querySelector('[data-replay-active="true"]:not([hidden])');
      if (host && typeof host.querySelector === 'function') {
        const btn = host.querySelector('[data-replay-action="' + domAction + '"]');
        if (btn && !btn.disabled && typeof btn.click === 'function') {
          btn.click();
          return true;
        }
      }
    }

    return false;
  }

  function matchControl(target, id) {
    if (!target) return null;
    if (typeof target.closest === 'function') {
      return target.closest('#' + id);
    }
    return target.id === id ? target : null;
  }

  function handleDocumentClick(event) {
    const target = event && event.target;
    if (!target) return;

    if (matchControl(target, FLIP_BTN_ID)) {
      if (event.preventDefault) event.preventDefault();
      const flipped = toggleBoardFlip();
      announceStatus(
        flipped
          ? 'Obrócono szachownicę: czarne na dole.'
          : 'Obrócono szachownicę: białe na dole.'
      );
      return;
    }
    if (matchControl(target, COPY_FEN_BTN_ID)) {
      if (event.preventDefault) event.preventDefault();
      copyCurrentFen();
      return;
    }
    if (matchControl(target, COPY_PGN_BTN_ID)) {
      if (event.preventDefault) event.preventDefault();
      copyCurrentPgn();
      return;
    }
    if (matchControl(target, HELP_BTN_ID)) {
      if (event.preventDefault) event.preventDefault();
      toggleHelpCard();
      return;
    }
    if (matchControl(target, HELP_CLOSE_BTN_ID)) {
      if (event.preventDefault) event.preventDefault();
      closeHelpCard({ restoreFocus: true });
    }
  }

  function handleKeydown(event) {
    if (!event) return;
    if (event.ctrlKey || event.altKey || event.metaKey) return;

    const key = event.key;
    if (!key) return;

    if (key === 'Escape') {
      if (isHelpOpen()) {
        if (event.preventDefault) event.preventDefault();
        closeHelpCard({ restoreFocus: true });
      }
      return;
    }

    if (isEditableTarget(event.target)) return;

    if (key === 'f' || key === 'F') {
      const board = getElement(BOARD_ID);
      if (!board || !isBoardVisible(board)) return;
      if (event.preventDefault) event.preventDefault();
      const flipped = toggleBoardFlip(board);
      announceStatus(
        flipped
          ? 'Obrócono szachownicę: czarne na dole.'
          : 'Obrócono szachownicę: białe na dole.'
      );
      return;
    }

    if (key === '?') {
      const card = getElement(HELP_CARD_ID);
      if (!card) return;
      if (event.preventDefault) event.preventDefault();
      toggleHelpCard();
      return;
    }

    if (key === 'ArrowLeft' || key === 'ArrowRight' || key === 'Home' || key === 'End') {
      if (isTablistTarget(event.target)) return;
      if (delegateReplayKey(key) && event.preventDefault) {
        event.preventDefault();
      }
    }
  }

  function wrapDrawHook() {
    if (!root || typeof root.draw !== 'function' || root.draw.__arenaBoardShortcutsWrapped) {
      return;
    }
    const origDraw = root.draw;
    const wrappedDraw = function (fen, moves) {
      const result = origDraw.apply(this, arguments);
      try {
        if (typeof fen === 'string' && isLikelyFen(fen)) {
          liveFen = fen.trim();
        }
        if (Array.isArray(moves)) {
          liveMoves = moves.slice();
        }
      } catch (_err) {
        // Never interrupt board rendering.
      }
      return result;
    };
    wrappedDraw.__arenaBoardShortcutsWrapped = true;
    root.draw = wrappedDraw;
  }

  function installHooks() {
    if (typeof document === 'undefined') return;
    if (!listenersInstalled && typeof document.addEventListener === 'function') {
      document.addEventListener('click', handleDocumentClick);
      document.addEventListener('keydown', handleKeydown);
      listenersInstalled = true;
    }
    wrapDrawHook();
    syncFlipButton(isBoardFlipped());
    syncHelpUi(isHelpOpen());
  }

  const api = Object.freeze({
    START_FEN,
    isEditableTarget,
    formatMovesAsPgn,
    toggleBoardFlip,
    isBoardFlipped,
    openHelpCard,
    closeHelpCard,
    toggleHelpCard,
    isHelpOpen,
    copyText,
    copyCurrentFen,
    copyCurrentPgn,
    getCurrentFen,
    getCurrentMoves,
    setLiveSnapshot,
    registerReplayController,
    unregisterReplayController,
    delegateReplayKey,
    handleKeydown,
    handleDocumentClick,
    installHooks,
  });

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  }
  if (root && typeof root === 'object') {
    root.ArenaBoardShortcuts = api;
  }
  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', installHooks, { once: true });
    } else {
      installHooks();
    }
  }
})(typeof window !== 'undefined' ? window : globalThis);
