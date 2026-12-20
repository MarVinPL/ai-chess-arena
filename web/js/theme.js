/* Issue #749 (EPIC #756): apply the saved light/dark choice before first paint.
   Without a saved choice the CSS follows prefers-color-scheme. The toggle UI
   arrives in #750 and calls window.arenaTheme.set('light'|'dark'|'system').
   #750: every [data-theme-toggle] button cycles system -> light -> dark. */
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
  var NEXT = { system: 'light', light: 'dark', dark: 'system' };
  var LABEL = { system: 'systemowy', light: 'jasny', dark: 'ciemny' };
  function label(button) {
    var mode = current();
    var text = button.querySelector('[data-theme-label]') || button;
    text.textContent = 'Motyw: ' + LABEL[mode];
    button.setAttribute('aria-label', 'Motyw: ' + LABEL[mode] + '. Zmień na: ' + LABEL[NEXT[mode]]);
    button.setAttribute('data-theme-mode', mode);
  }
  function bind() {
    var buttons = document.querySelectorAll('[data-theme-toggle]');
    Array.prototype.forEach.call(buttons, function (button) {
      label(button);
      button.addEventListener('click', function () {
        set(NEXT[current()]);
        Array.prototype.forEach.call(buttons, label);
        try { document.dispatchEvent(new Event('arena-theme-change')); } catch (e) { /* old engines: no redraw hook */ }
      });
    });
  }
  apply(read());
  window.arenaTheme = { set: set, current: current };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', bind);
  else bind();
}());
