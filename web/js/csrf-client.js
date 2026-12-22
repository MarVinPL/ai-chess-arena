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
  window.fetch = function (input, init) {
    var options = init || {};
    var method = String(options.method || (input && input.method) || 'GET').toUpperCase();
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
    result.then(function (response) {
      try {
        var target = new URL(typeof input === 'string' ? input : (input && input.url) || '', window.location.href);
        if (response && response.status === 401 && target.origin === window.location.origin &&
            target.pathname.indexOf('/api/') === 0 && !/^\/api\/(auth|remote-workers)\//.test(target.pathname) &&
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
})();
