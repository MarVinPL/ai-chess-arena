/* Issue #749 (EPIC #756): apply the saved light/dark choice before first paint.
   Without a saved choice the CSS follows prefers-color-scheme. The toggle UI
   arrives in #750 and calls window.arenaTheme.set('light'|'dark'|'system'). */
(function () {
  'use strict';
  var KEY = 'arena-theme';
  var root = document.documentElement;
  function read() {
    try { return window.localStorage.getItem(KEY); } catch (e) { return null; }
  }
  function apply(mode) {
    if (mode === 'light' || mode === 'dark') root.setAttribute('data-theme', mode);
    else root.removeAttribute('data-theme');
  }
  function set(mode) {
    var value = mode === 'light' || mode === 'dark' ? mode : 'system';
    try {
      if (value === 'system') window.localStorage.removeItem(KEY);
      else window.localStorage.setItem(KEY, value);
    } catch (e) { /* storage blocked: apply for this page only */ }
    apply(value);
    return value;
  }
  function current() {
    var saved = read();
    if (saved === 'light' || saved === 'dark') return saved;
    return 'system';
  }
  apply(read());
  window.arenaTheme = { set: set, current: current };
}());
