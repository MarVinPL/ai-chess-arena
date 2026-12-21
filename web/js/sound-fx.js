/* Issue #835: Optional client-side synthesized chess move sound effects (Web Audio API, muted by default). */
(function (root) {
  'use strict';

  const STORAGE_KEY = 'arena_sound_fx_enabled';
  const TOGGLE_BTN_ID = 'sound-fx-toggle';
  const LABEL_OFF = 'Dźwięk: wył.';
  const LABEL_ON = 'Dźwięk: wł.';

  const CASTLE_UCIS = new Set(['e1g1', 'e1c1', 'e8g8', 'e8c8']);
  const TERMINAL_STAGES = new Set([
    'game_finished',
    'game_adjudicated',
    'game_failed',
    'completed',
  ]);
  const TERMINAL_GAME_STATES = new Set([
    'finished',
    'completed',
    'ended',
    'over',
    'aborted',
    'adjudicated',
    'failed',
  ]);
  const TERMINAL_STATUSES = new Set([
    'finished',
    'completed',
    'ended',
    'over',
    'checkmate',
    'stalemate',
    'draw',
    'resigned',
    'timeout',
    'adjudicated',
    'aborted',
    'failed',
  ]);
  const TERMINAL_RESULTS = new Set(['1-0', '0-1', '1/2-1/2']);

  function freezeProfile(profile) {
    const frozenNotes = Object.freeze(
      profile.notes.map((note) => Object.freeze(Object.assign({}, note)))
    );
    return Object.freeze(Object.assign({}, profile, { notes: frozenNotes }));
  }

  const SOUND_PROFILES = Object.freeze({
    move: freezeProfile({
      type: 'triangle',
      freq: 330,
      duration: 0.075,
      gain: 0.14,
      notes: [
        { type: 'triangle', freq: 330, endFreq: 220, start: 0, duration: 0.055, gain: 0.14 },
      ],
    }),
    capture: freezeProfile({
      type: 'sawtooth',
      freq: 260,
      duration: 0.12,
      gain: 0.16,
      notes: [
        { type: 'sawtooth', freq: 260, endFreq: 140, start: 0, duration: 0.07, gain: 0.15 },
        { type: 'triangle', freq: 420, endFreq: 210, start: 0.03, duration: 0.075, gain: 0.13 },
      ],
    }),
    check: freezeProfile({
      type: 'sine',
      freq: 660,
      duration: 0.2,
      gain: 0.16,
      notes: [
        { type: 'sine', freq: 660, start: 0, duration: 0.08, gain: 0.15 },
        { type: 'triangle', freq: 880, start: 0.085, duration: 0.11, gain: 0.16 },
      ],
    }),
    castle: freezeProfile({
      type: 'triangle',
      freq: 310,
      duration: 0.17,
      gain: 0.14,
      notes: [
        { type: 'triangle', freq: 310, endFreq: 260, start: 0, duration: 0.055, gain: 0.13 },
        { type: 'triangle', freq: 440, endFreq: 370, start: 0.075, duration: 0.08, gain: 0.14 },
      ],
    }),
    gameEnd: freezeProfile({
      type: 'sine',
      freq: 523.25,
      duration: 0.36,
      gain: 0.16,
      notes: [
        { type: 'sine', freq: 523.25, start: 0, duration: 0.1, gain: 0.14 },
        { type: 'sine', freq: 659.25, start: 0.1, duration: 0.1, gain: 0.15 },
        { type: 'triangle', freq: 783.99, start: 0.2, duration: 0.16, gain: 0.16 },
      ],
    }),
  });

  function lowerText(value) {
    return typeof value === 'string' ? value.trim().toLowerCase() : '';
  }

  function trimText(value) {
    return typeof value === 'string' ? value.trim() : '';
  }

  function isGameEndedState(liveState) {
    if (!liveState || typeof liveState !== 'object') return false;
    if (liveState.game_over === true || liveState.is_game_over === true) return true;
    if (TERMINAL_GAME_STATES.has(lowerText(liveState.game_state))) return true;
    if (TERMINAL_STAGES.has(lowerText(liveState.stage))) return true;
    if (TERMINAL_STATUSES.has(lowerText(liveState.status))) return true;
    if (TERMINAL_RESULTS.has(trimText(liveState.result))) return true;
    return false;
  }

  function extractMoveFields(move, liveState) {
    let candidate = move;
    if (!candidate && liveState && typeof liveState === 'object') {
      if (liveState.last_move) {
        candidate = liveState.last_move;
      } else if (Array.isArray(liveState.moves) && liveState.moves.length > 0) {
        candidate = liveState.moves[liveState.moves.length - 1];
      }
    }

    let san = '';
    let uci = '';
    let obj = null;

    if (typeof candidate === 'string') {
      const cleaned = candidate.trim();
      if (/^[a-h][1-8][a-h][1-8][qrbn]?$/i.test(cleaned)) {
        uci = cleaned.toLowerCase();
      } else {
        san = cleaned;
      }
    } else if (candidate && typeof candidate === 'object') {
      obj = candidate;
      san = trimText(candidate.san || candidate.move || '');
      uci = lowerText(candidate.uci || '');
      if (!uci && /^[a-h][1-8][a-h][1-8][qrbn]?$/i.test(san)) {
        uci = san.toLowerCase();
        san = '';
      }
    }

    return { san, uci, obj };
  }

  /**
   * Classifies a chess move / live state into one of the five sound profiles:
   * 'gameEnd' | 'check' | 'castle' | 'capture' | 'move'.
   */
  function classifyMoveSound(move, prevMoves, liveState) {
    void prevMoves;
    const { san, uci, obj } = extractMoveFields(move, liveState);

    if (
      san.includes('#') ||
      (obj && (obj.checkmate === true || obj.is_checkmate === true || obj.game_over === true)) ||
      isGameEndedState(liveState)
    ) {
      return 'gameEnd';
    }

    if (
      san.includes('+') ||
      (obj && (obj.check === true || obj.is_check === true)) ||
      (liveState && typeof liveState === 'object' && (liveState.in_check === true || liveState.is_check === true))
    ) {
      return 'check';
    }

    const sanIsCastle = /^(?:O-O(?:-O)?|0-0(?:-0)?)[+#!?]*$/i.test(san);
    const uciIsCastle =
      Boolean(uci) &&
      CASTLE_UCIS.has(uci) &&
      (!san || sanIsCastle || /^K/i.test(san) || san.toLowerCase() === uci);

    if (
      sanIsCastle ||
      uciIsCastle ||
      (obj && (obj.castle === true || obj.is_castle === true || obj.is_castling === true))
    ) {
      return 'castle';
    }

    if (
      san.includes('x') ||
      (obj && (Boolean(obj.captured) || Boolean(obj.captured_piece) || obj.capture === true || obj.is_capture === true))
    ) {
      return 'capture';
    }

    return 'move';
  }

  function safeDefaultStorage(host) {
    try {
      if (host && host.localStorage && typeof host.localStorage.getItem === 'function') {
        return host.localStorage;
      }
    } catch (_err) {
      // Storage may be blocked in restricted browsing contexts.
    }
    return null;
  }

  function defaultAudioContextFactory() {
    const Ctor =
      root && (typeof root.AudioContext === 'function'
        ? root.AudioContext
        : typeof root.webkitAudioContext === 'function'
          ? root.webkitAudioContext
          : null);
    if (!Ctor) return null;
    try {
      return new Ctor();
    } catch (_err) {
      return null;
    }
  }

  function readPersistedEnabled(storage) {
    if (!storage || typeof storage.getItem !== 'function') return false;
    try {
      const raw = storage.getItem(STORAGE_KEY);
      return raw === 'true' || raw === '1';
    } catch (_err) {
      return false;
    }
  }

  function writePersistedEnabled(storage, enabled) {
    if (!storage || typeof storage.setItem !== 'function') return;
    try {
      storage.setItem(STORAGE_KEY, enabled ? 'true' : 'false');
    } catch (_err) {
      // Ignore quota / privacy mode errors.
    }
  }

  function computeGameKey(liveState) {
    if (!liveState || typeof liveState !== 'object') return 'default';
    if (liveState.game_id !== undefined && liveState.game_id !== null && String(liveState.game_id) !== '') {
      return 'game:' + String(liveState.game_id);
    }
    if (liveState.pairing_id !== undefined && liveState.pairing_id !== null && String(liveState.pairing_id) !== '') {
      return 'pairing:' + String(liveState.pairing_id);
    }
    const white = trimText(liveState.white);
    const black = trimText(liveState.black);
    if (white || black) {
      return 'players:' + white + '|' + black;
    }
    return 'default';
  }

  function extractMoveListInfo(liveState) {
    if (!liveState || typeof liveState !== 'object') {
      return { moves: [], count: 0, latest: null };
    }
    if (Array.isArray(liveState.moves)) {
      const count = liveState.moves.length;
      return {
        moves: liveState.moves.slice(),
        count,
        latest: count > 0 ? liveState.moves[count - 1] : (liveState.last_move || null),
      };
    }
    const explicitCount =
      typeof liveState.move_count === 'number' && Number.isFinite(liveState.move_count) && liveState.move_count >= 0
        ? Math.floor(liveState.move_count)
        : liveState.last_move && typeof liveState.last_move.ply === 'number' && liveState.last_move.ply >= 1
          ? Math.floor(liveState.last_move.ply)
          : 0;
    return {
      moves: liveState.last_move ? [liveState.last_move] : [],
      count: explicitCount,
      latest: liveState.last_move || null,
    };
  }

  function setAudioParam(param, value, time) {
    if (!param) return;
    if (typeof param.setValueAtTime === 'function') {
      param.setValueAtTime(value, time);
    } else if ('value' in param) {
      param.value = value;
    }
  }

  function rampAudioParam(param, value, endTime, exponential) {
    if (!param) return;
    if (exponential && value > 0 && typeof param.exponentialRampToValueAtTime === 'function') {
      param.exponentialRampToValueAtTime(value, endTime);
    } else if (typeof param.linearRampToValueAtTime === 'function') {
      param.linearRampToValueAtTime(value, endTime);
    } else if (typeof param.setValueAtTime === 'function') {
      param.setValueAtTime(value, endTime);
    }
  }

  /**
   * Creates a stateful Web Audio sound engine (muted by default).
   */
  function createSoundEngine(options) {
    const opts = options && typeof options === 'object' ? options : {};
    const hasCustomStorage = Object.prototype.hasOwnProperty.call(opts, 'storage');
    const storage = hasCustomStorage ? opts.storage : safeDefaultStorage(root);
    const contextFactory =
      typeof opts.audioContextFactory === 'function'
        ? opts.audioContextFactory
        : defaultAudioContextFactory;
    const onChange = typeof opts.onChange === 'function' ? opts.onChange : null;

    let enabled = readPersistedEnabled(storage);
    let audioCtx = null;

    let initialized = false;
    let lastGameKey = '';
    let lastMoveCount = 0;
    let lastMoves = [];
    let lastFinished = false;

    function notifyChange() {
      if (!onChange) return;
      try {
        onChange({ enabled });
      } catch (_err) {
        // UI listeners must never disrupt engine state.
      }
    }

    function getAudioContext() {
      if (audioCtx && audioCtx.state !== 'closed') {
        return audioCtx;
      }
      audioCtx = null;
      try {
        const created = contextFactory();
        if (
          created &&
          typeof created.createOscillator === 'function' &&
          typeof created.createGain === 'function'
        ) {
          audioCtx = created;
        }
      } catch (_err) {
        audioCtx = null;
      }
      return audioCtx;
    }

    function isEnabled() {
      return enabled;
    }

    function setEnabled(next) {
      const value = Boolean(next);
      enabled = value;
      writePersistedEnabled(storage, enabled);
      notifyChange();
      return enabled;
    }

    function toggle() {
      return setEnabled(!enabled);
    }

    function play(kind) {
      if (!enabled) return false;
      const profile =
        typeof kind === 'string' && Object.prototype.hasOwnProperty.call(SOUND_PROFILES, kind)
          ? SOUND_PROFILES[kind]
          : SOUND_PROFILES.move;

      const ctx = getAudioContext();
      if (!ctx) return false;

      try {
        if (ctx.state === 'suspended' && typeof ctx.resume === 'function') {
          const maybePromise = ctx.resume();
          if (maybePromise && typeof maybePromise.catch === 'function') {
            maybePromise.catch(() => {});
          }
        }

        const baseTime =
          typeof ctx.currentTime === 'number' && Number.isFinite(ctx.currentTime)
            ? ctx.currentTime
            : 0;

        for (let i = 0; i < profile.notes.length; i += 1) {
          const note = profile.notes[i];
          const osc = ctx.createOscillator();
          const gainNode = ctx.createGain();
          if (!osc || !gainNode) continue;

          const startAt = baseTime + (typeof note.start === 'number' ? note.start : 0);
          const duration = typeof note.duration === 'number' && note.duration > 0 ? note.duration : 0.08;
          const stopAt = startAt + duration;
          const peakGain = typeof note.gain === 'number' && note.gain > 0 ? note.gain : (profile.gain || 0.14);

          osc.type = note.type || profile.type || 'sine';
          setAudioParam(osc.frequency, note.freq, startAt);
          if (typeof note.endFreq === 'number' && note.endFreq > 0 && note.endFreq !== note.freq) {
            rampAudioParam(osc.frequency, note.endFreq, stopAt, true);
          }

          setAudioParam(gainNode.gain, 0.0001, startAt);
          rampAudioParam(gainNode.gain, peakGain, startAt + Math.min(0.008, duration * 0.2), false);
          rampAudioParam(gainNode.gain, 0.0001, stopAt, true);

          if (typeof osc.connect === 'function') {
            osc.connect(gainNode);
          }
          if (typeof gainNode.connect === 'function' && ctx.destination) {
            gainNode.connect(ctx.destination);
          }
          if (typeof osc.start === 'function') {
            osc.start(startAt);
          }
          if (typeof osc.stop === 'function') {
            osc.stop(stopAt + 0.005);
          }
        }
        return true;
      } catch (_err) {
        return false;
      }
    }

    function handleLiveUpdate(liveState) {
      if (!liveState || typeof liveState !== 'object') return null;

      const gameKey = computeGameKey(liveState);
      const { moves, count, latest } = extractMoveListInfo(liveState);
      const finished = isGameEndedState(liveState);

      if (!initialized) {
        initialized = true;
        lastGameKey = gameKey;
        lastMoveCount = count;
        lastMoves = moves;
        lastFinished = finished;
        return null;
      }

      const prevMoves = lastMoves;
      let kindToPlay = null;

      if (gameKey !== lastGameKey) {
        if (count === 1 && latest) {
          kindToPlay = classifyMoveSound(latest, [], liveState);
        }
      } else if (count > lastMoveCount) {
        kindToPlay = classifyMoveSound(latest, prevMoves, liveState);
      } else if (count < lastMoveCount) {
        if (count === 1 && latest) {
          kindToPlay = classifyMoveSound(latest, [], liveState);
        }
      } else if (finished && !lastFinished) {
        kindToPlay = 'gameEnd';
      }

      lastGameKey = gameKey;
      lastMoveCount = count;
      lastMoves = moves;
      lastFinished = finished;

      if (!kindToPlay) return null;
      return play(kindToPlay) ? kindToPlay : null;
    }

    function reset() {
      initialized = false;
      lastGameKey = '';
      lastMoveCount = 0;
      lastMoves = [];
      lastFinished = false;
    }

    return Object.freeze({
      isEnabled,
      setEnabled,
      toggle,
      play,
      handleLiveUpdate,
      reset,
    });
  }

  function isWatchedLiveRequest(input, init, baseOrigin) {
    const method = (init && init.method) || (input && typeof input === 'object' && input.method) || 'GET';
    if (String(method).toUpperCase() !== 'GET') return false;

    let rawUrl = '';
    if (typeof input === 'string') rawUrl = input;
    else if (input && typeof input === 'object' && typeof input.url === 'string') rawUrl = input.url;
    else if (input && typeof input.href === 'string') rawUrl = input.href;
    if (!rawUrl) return false;

    let pathname = '';
    try {
      const parsed = new URL(rawUrl, baseOrigin || 'http://localhost');
      pathname = parsed.pathname;
    } catch (_err) {
      pathname = rawUrl.split('?')[0];
    }

    return pathname === '/api/live';
  }

  function installFetchObserver(targetWindow, targetEngine) {
    if (!targetWindow || typeof targetWindow.fetch !== 'function' || !targetEngine) {
      return () => {};
    }
    if (targetWindow.fetch.__arenaSoundFxWrapped) {
      return () => {};
    }

    const originalFetch = targetWindow.fetch;
    const baseOrigin =
      targetWindow.location && targetWindow.location.origin && targetWindow.location.origin !== 'null'
        ? targetWindow.location.origin
        : 'http://localhost';

    function wrappedFetch(input, init) {
      const promise = originalFetch.apply(this, arguments);
      if (isWatchedLiveRequest(input, init, baseOrigin) && promise && typeof promise.then === 'function') {
        promise
          .then((response) => {
            if (!response || !response.ok || typeof response.clone !== 'function') return;
            const cloned = response.clone();
            if (!cloned || typeof cloned.json !== 'function') return;
            cloned
              .json()
              .then((data) => {
                try {
                  targetEngine.handleLiveUpdate(data);
                } catch (_err) {
                  // Passive observer must never affect caller behavior.
                }
              })
              .catch(() => {});
          })
          .catch(() => {});
      }
      return promise;
    }

    wrappedFetch.__arenaSoundFxWrapped = true;
    targetWindow.fetch = wrappedFetch;

    return () => {
      if (targetWindow.fetch === wrappedFetch) {
        targetWindow.fetch = originalFetch;
      }
    };
  }

  function syncToggleButton(btn, enabled) {
    if (!btn) return;
    const state = Boolean(enabled);
    if (typeof btn.setAttribute === 'function') {
      btn.setAttribute('aria-pressed', state ? 'true' : 'false');
      btn.setAttribute('data-sound-enabled', state ? 'true' : 'false');
    }
    btn.textContent = state ? LABEL_ON : LABEL_OFF;
  }

  function matchToggleControl(target) {
    if (!target) return null;
    if (typeof target.closest === 'function') {
      return target.closest('#' + TOGGLE_BTN_ID);
    }
    return target.id === TOGGLE_BTN_ID ? target : null;
  }

  let clickListenerInstalled = false;

  function installUi(doc, win, targetEngine) {
    if (!doc || !targetEngine) return () => {};
    const getButton = () => (typeof doc.getElementById === 'function' ? doc.getElementById(TOGGLE_BTN_ID) : null);

    syncToggleButton(getButton(), targetEngine.isEnabled());

    if (!clickListenerInstalled && typeof doc.addEventListener === 'function') {
      doc.addEventListener('click', (event) => {
        const target = event && event.target;
        const btn = matchToggleControl(target);
        if (!btn) return;
        if (event.preventDefault) event.preventDefault();
        const nextEnabled = targetEngine.toggle();
        syncToggleButton(btn, nextEnabled);
      });
      clickListenerInstalled = true;
    }

    return installFetchObserver(win, targetEngine);
  }

  const baseApi = {
    STORAGE_KEY,
    SOUND_PROFILES,
    LABEL_OFF,
    LABEL_ON,
    classifyMoveSound,
    createSoundEngine,
    isWatchedLiveRequest,
    installFetchObserver,
    syncToggleButton,
    installUi,
  };

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = Object.freeze(Object.assign({}, baseApi));
  }

  if (root && typeof root === 'object') {
    if (typeof document !== 'undefined') {
      const defaultEngine = createSoundEngine({
        onChange: ({ enabled }) => {
          const btn =
            typeof document.getElementById === 'function'
              ? document.getElementById(TOGGLE_BTN_ID)
              : null;
          syncToggleButton(btn, enabled);
        },
      });

      const boot = () => {
        installUi(document, root, defaultEngine);
      };

      if (document.readyState === 'loading' && typeof document.addEventListener === 'function') {
        document.addEventListener('DOMContentLoaded', boot, { once: true });
      } else {
        boot();
      }

      root.ArenaSoundFx = Object.freeze(
        Object.assign({}, baseApi, {
          engine: defaultEngine,
          isEnabled: defaultEngine.isEnabled,
          setEnabled: defaultEngine.setEnabled,
          toggle: defaultEngine.toggle,
          play: defaultEngine.play,
          handleLiveUpdate: defaultEngine.handleLiveUpdate,
          reset: defaultEngine.reset,
        })
      );
    } else {
      root.ArenaSoundFx = Object.freeze(Object.assign({}, baseApi));
    }
  }
})(typeof window !== 'undefined' ? window : globalThis);
