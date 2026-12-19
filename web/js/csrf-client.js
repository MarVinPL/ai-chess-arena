// RBAC V2 client half: remember the per-session CSRF token returned at login and
// send it on same-origin state-changing requests. Inert under V1 (no token stored).
(function () {
  'use strict';
  var KEY = 'arena_csrf_v2';
  var nativeFetch = window.fetch;
  if (typeof nativeFetch !== 'function' || window.__arenaCsrfClient) return;
  window.__arenaCsrfClient = true;
  function token() {
    try { return window.sessionStorage.getItem(KEY) || ''; } catch (e) { return ''; }
  }
  window.arenaCsrf = {
    set: function (value) {
      try {
        if (typeof value === 'string' && value) window.sessionStorage.setItem(KEY, value);
        else window.sessionStorage.removeItem(KEY);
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
    if (method === 'POST' && typeof input === 'string' && /\/api\/auth\/logout$/.test(input)) {
      window.arenaCsrf.clear();
    }
    return result;
  };
})();
