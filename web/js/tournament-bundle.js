/* Issue #677: Full tournament export bundle (JSON) button in tournament details. */
(() => {
  'use strict';

  const ACTIONS_ID = 'tournament-bundle-actions';
  const LINK_ID = 'tournament-bundle-export';
  const LABEL_TEXT = 'Eksportuj paczkę turnieju (JSON)';
  const VIEW_PATH_RE = /^\/api\/tournaments\/([1-9][0-9]{0,17})\/view$/;

  let activeTournamentId = null;
  let fetchWrapped = false;
  let latestViewSeq = 0;

  function parseTournamentId(value) {
    if (typeof value === 'number') {
      return Number.isSafeInteger(value) && value >= 1 ? value : null;
    }
    if (typeof value === 'string' && /^[1-9][0-9]{0,17}$/.test(value.trim())) {
      const parsed = Number(value.trim());
      return Number.isSafeInteger(parsed) && parsed >= 1 ? parsed : null;
    }
    return null;
  }

  function parseTournamentViewUrl(input) {
    let raw = '';
    if (typeof input === 'string') {
      raw = input;
    } else if (input && typeof input.url === 'string') {
      raw = input.url;
    }
    if (!raw) return null;
    let pathname = raw;
    try {
      const base = (typeof window !== 'undefined' && window.location && window.location.origin)
        ? window.location.origin
        : 'http://arena.local';
      pathname = new URL(raw, base).pathname;
    } catch (_err) {
      pathname = raw.split('?')[0].split('#')[0];
    }
    const match = VIEW_PATH_RE.exec(pathname);
    return match ? parseTournamentId(match[1]) : null;
  }

  function buildBundleUrl(tournamentId) {
    const id = parseTournamentId(tournamentId);
    return id === null ? null : '/api/tournaments/' + id + '/bundle';
  }

  function buildBundleFilename(tournamentId) {
    const id = parseTournamentId(tournamentId);
    return id === null ? null : 'tournament-' + id + '-bundle.json';
  }

  function getElements() {
    if (typeof document === 'undefined' || typeof document.getElementById !== 'function') {
      return { actions: null, link: null };
    }
    return {
      actions: document.getElementById(ACTIONS_ID),
      link: document.getElementById(LINK_ID),
    };
  }

  function clearActiveTournament() {
    activeTournamentId = null;
    const { actions, link } = getElements();
    if (link) {
      link.setAttribute('href', '#');
      link.removeAttribute('download');
      link.removeAttribute('data-tournament-id');
      link.setAttribute('aria-label', LABEL_TEXT);
    }
    if (actions) {
      actions.hidden = true;
    }
    return false;
  }

  function setActiveTournament(tournamentId, tournamentName) {
    const id = parseTournamentId(tournamentId);
    if (id === null) {
      return clearActiveTournament();
    }
    const url = buildBundleUrl(id);
    const filename = buildBundleFilename(id);
    activeTournamentId = id;
    const { actions, link } = getElements();
    if (link) {
      link.setAttribute('href', url);
      link.setAttribute('download', filename);
      link.setAttribute('data-tournament-id', String(id));
      const cleanName = typeof tournamentName === 'string' ? tournamentName.trim() : '';
      const aria = cleanName
        ? LABEL_TEXT + ' — #' + id + ' ' + cleanName
        : LABEL_TEXT + ' — #' + id;
      link.setAttribute('aria-label', aria);
      if (!link.textContent || !link.textContent.trim()) {
        link.textContent = LABEL_TEXT;
      }
    }
    if (actions) {
      actions.hidden = false;
    }
    return true;
  }

  function getActiveTournamentId() {
    return activeTournamentId;
  }

  function installFetchObserver() {
    if (fetchWrapped || typeof window === 'undefined' || typeof window.fetch !== 'function') {
      return;
    }
    fetchWrapped = true;
    const originalFetch = window.fetch.bind(window);
    window.fetch = function observedTournamentBundleFetch(input, init) {
      const method = String((init && init.method) || (input && input.method) || 'GET').toUpperCase();
      const viewId = method === 'GET' ? parseTournamentViewUrl(input) : null;
      const seq = viewId !== null ? ++latestViewSeq : 0;
      const pending = originalFetch(input, init);
      if (viewId !== null && pending && typeof pending.then === 'function') {
        pending.then(
          (response) => {
            if (seq !== latestViewSeq) return;
            if (!response || !response.ok) {
              clearActiveTournament();
              return;
            }
            setActiveTournament(viewId);
            if (typeof response.clone === 'function') {
              try {
                response.clone().json().then((payload) => {
                  if (seq !== latestViewSeq || !payload || typeof payload !== 'object') return;
                  const t = payload.tournament;
                  if (t && typeof t === 'object') {
                    const resolvedId = parseTournamentId(t.id) || viewId;
                    setActiveTournament(resolvedId, typeof t.name === 'string' ? t.name : '');
                  }
                }).catch(() => {});
              } catch (_err) {
                // Keep URL-derived tournament ID when cloning is unavailable.
              }
            }
          },
          () => {
            if (seq === latestViewSeq) {
              clearActiveTournament();
            }
          }
        );
      }
      return pending;
    };
  }

  installFetchObserver();

  const api = Object.freeze({
    parseTournamentId,
    parseTournamentViewUrl,
    buildBundleUrl,
    buildBundleFilename,
    setActiveTournament,
    clearActiveTournament,
    getActiveTournamentId,
  });

  if (typeof window !== 'undefined') {
    window.ArenaTournamentBundle = api;
  }
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  }
})();
