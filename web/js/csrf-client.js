// RBAC V2 client half: remember the per-session CSRF token returned at login and
// send it on same-origin state-changing requests. Inert under V1 (no token stored).
// localStorage, not sessionStorage (#907): the session cookie is shared by all tabs
// and outlives them, so the token has to as well, or every POST (logout too) is 403.
(function () {
  'use strict';
  var KEY = 'arena_csrf_v2';
  var nativeFetch = window.fetch;
  if (typeof nativeFetch !== 'function' || window.__arenaCsrfClient) return;
  window.__arenaCsrfClient = true;
  function token() {
    try { return window.localStorage.getItem(KEY) || ''; } catch (e) { return ''; }
  }
  window.arenaCsrf = {
    set: function (value) {
      try {
        if (typeof value === 'string' && value) window.localStorage.setItem(KEY, value);
        else window.localStorage.removeItem(KEY);
      } catch (e) { /* storage unavailable: V2 mutations will be refused server-side */ }
    },
    clear: function () { this.set(''); }
  };
  // Role of the signed-in account (#692), written into <html> by the server under V2.
  // Without it (V1) nothing below applies. Display only: the server checks every request.
  var RANK = { VIEWER: 0, OPERATOR: 1, ADMIN: 2 };
  var mark = (window.document && window.document.documentElement && window.document.documentElement.dataset) || {};
  var role = Object.prototype.hasOwnProperty.call(RANK, mark.arenaRole || '') ? mark.arenaRole : null;
  window.arenaCan = function (minimum) { return role === null || RANK[role] >= RANK[minimum]; };
  // Reads each role may make; tests/test_web_role_ui.py keeps this equal to arena_route_policy.
  var VIEWER_READS = /^\/api\/(auth\/.*|state|live|tournament-notifications|tournament-events|games(\/.*)?|models|league(\/engine)?|tournaments|tournaments\/\d+\/(statistics|view))$/;
  var OPERATOR_READS = /^\/api\/(model-permissions|model-review-submissions|model-admission|remote-workers\/(metrics|registry|versions|update-history|commands)|arena-graph\/model|android-worker\/.*|tournaments\/\d+\/preflight)$/;
  window.arenaMayRead = function (path) {
    return role === null || role === 'ADMIN' || path.indexOf('/api/') !== 0 || VIEWER_READS.test(path) ||
      (role === 'OPERATOR' && OPERATOR_READS.test(path));
  };
  window.fetch = function (input, init) {
    var options = init || {};
    var method = String(options.method || (input && input.method) || 'GET').toUpperCase();
    if (method === 'GET' && role !== null) {
      // The panel polls sections this role cannot see. Answer here instead of asking for a 403 every second.
      var read = new URL(typeof input === 'string' ? input : (input && input.url) || '', window.location.href);
      if (read.origin === window.location.origin && !window.arenaMayRead(read.pathname)) {
        return Promise.resolve(new Response(JSON.stringify({ error: 'Brak uprawnień' }),
          { status: 403, headers: { 'Content-Type': 'application/json' } }));
      }
    }
    var value = token();
    if (value && method !== 'GET' && method !== 'HEAD' && method !== 'OPTIONS') {
      var url = new URL(typeof input === 'string' ? input : (input && input.url) || '', window.location.href);
      if (url.origin === window.location.origin) {
        var headers = new Headers(options.headers || (input && input.headers) || undefined);
        headers.set('X-CSRF-Token', value);
        options = Object.assign({}, options, { headers: headers });
      }
    }
    var result = nativeFetch.call(this, input, options);
    // Expired session: send the user to the login form instead of leaving a dead panel.
    // The Workers page shows its own "Sesja wygasła" notice, so its calls are left alone.
    // Admin forms answer 401 for a mistyped password too, and show that themselves.
    result.then(function (response) {
      try {
        var target = new URL(typeof input === 'string' ? input : (input && input.url) || '', window.location.href);
        if (response && response.status === 401 && target.origin === window.location.origin &&
            target.pathname.indexOf('/api/') === 0 && !/^\/api\/(auth|admin|remote-workers)\//.test(target.pathname) &&
            window.location.pathname !== '/login') {
          window.arenaCsrf.clear();
          window.location.assign('/login?expired=1');
        }
      } catch (e) { /* never break the page because of the redirect helper */ }
    }, function () { /* network errors are handled by the caller */ });
    if (method === 'POST' && typeof input === 'string' && /\/api\/auth\/logout$/.test(input)) {
      window.arenaCsrf.clear();
    }
    return result;
  };
  // Settings -> "Konto i dostęp": who is signed in and, for an Admin, the way to the accounts.
  function showAccount() {
    var panel = window.document.getElementById('account-access');
    if (!panel || role === null) return;
    window.document.getElementById('account-access-user').textContent = mark.arenaUser || '—';
    window.document.getElementById('account-access-role').textContent = {
      VIEWER: 'Obserwator: podgląd partii, turniejów i rankingów.',
      OPERATOR: 'Operator: podgląd oraz start i zatrzymanie turniejów.',
      ADMIN: 'Administrator: pełny dostęp.'
    }[role];
    panel.hidden = false;
  }
  if (role !== null) {
    if (window.document.readyState === 'loading') window.document.addEventListener('DOMContentLoaded', showAccount);
    else showAccount();
  }
})();
