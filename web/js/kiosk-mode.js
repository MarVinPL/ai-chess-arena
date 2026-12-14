/* Issue #653: Stream / Kiosk fullscreen view mode for the live match panel. */
(() => {
  'use strict';

  const TOGGLE_ID = 'kiosk-mode-toggle';
  const EXIT_ID = 'kiosk-mode-exit';
  const ACTIVE_CLASS = 'kiosk-mode';

  let active = false;
  let enteredFullscreen = false;

  function getToggleButton() {
    return document.getElementById(TOGGLE_ID);
  }

  function getExitButton() {
    let btn = document.getElementById(EXIT_ID);
    if (!btn && document.body && typeof document.createElement === 'function') {
      btn = document.createElement('button');
      btn.id = EXIT_ID;
      btn.type = 'button';
      btn.className = 'kiosk-exit-btn secondary';
      btn.setAttribute('aria-label', 'Wyjdź z trybu Kiosk (Esc)');
      btn.setAttribute('data-icon', 'x');
      btn.textContent = 'Wyjdź z trybu Kiosk (Esc)';
      btn.hidden = true;
      document.body.appendChild(btn);
    }
    return btn;
  }

  function ensureLiveViewActive() {
    const liveView = document.getElementById('view-live');
    if (liveView && liveView.hidden) {
      const liveLink = document.querySelector?.('[data-view-link="live"]');
      if (liveLink && typeof liveLink.click === 'function') {
        liveLink.click();
      } else {
        liveView.hidden = false;
      }
    }
  }

  function syncUi() {
    const body = document.body;
    const root = document.documentElement;
    if (body) {
      if (active) {
        body.classList?.add(ACTIVE_CLASS);
        if (body.dataset) body.dataset.kioskMode = 'true';
        else body.setAttribute?.('data-kiosk-mode', 'true');
      } else {
        body.classList?.remove(ACTIVE_CLASS);
        if (body.dataset) delete body.dataset.kioskMode;
        else body.removeAttribute?.('data-kiosk-mode');
      }
    }
    if (root && root.classList) {
      if (active) root.classList.add(ACTIVE_CLASS);
      else root.classList.remove(ACTIVE_CLASS);
    }
    const toggleBtn = getToggleButton();
    if (toggleBtn) {
      toggleBtn.setAttribute('aria-pressed', active ? 'true' : 'false');
    }
    const exitBtn = document.getElementById(EXIT_ID) || (active ? getExitButton() : null);
    if (exitBtn) {
      exitBtn.hidden = !active;
    }
  }

  function requestBrowserFullscreen() {
    const target = document.documentElement;
    if (!target || typeof target.requestFullscreen !== 'function') return;
    try {
      const result = target.requestFullscreen();
      enteredFullscreen = true;
      if (result && typeof result.catch === 'function') {
        result.catch(() => {
          enteredFullscreen = false;
        });
      }
    } catch (_err) {
      enteredFullscreen = false;
    }
  }

  function exitBrowserFullscreen() {
    enteredFullscreen = false;
    if (!document.fullscreenElement || typeof document.exitFullscreen !== 'function') return;
    try {
      const result = document.exitFullscreen();
      if (result && typeof result.catch === 'function') {
        result.catch(() => {});
      }
    } catch (_err) {
      // Graceful fallback when Fullscreen API is restricted.
    }
  }

  function enter(options = {}) {
    ensureLiveViewActive();
    active = true;
    syncUi();
    if (options.fullscreen !== false) {
      requestBrowserFullscreen();
    }
    return active;
  }

  function exit(options = {}) {
    const wasActive = active;
    active = false;
    syncUi();
    if (options.fullscreen !== false) {
      exitBrowserFullscreen();
    }
    if (wasActive && options.restoreFocus) {
      const toggleBtn = getToggleButton();
      if (toggleBtn && typeof toggleBtn.focus === 'function') {
        toggleBtn.focus({ preventScroll: true });
      }
    }
    return active;
  }

  function toggle(options = {}) {
    return active ? exit(options) : enter(options);
  }

  function reset() {
    return exit({ fullscreen: true, restoreFocus: false });
  }

  function isActive() {
    return active;
  }

  function handleDocumentClick(event) {
    const target = event?.target;
    const toggleMatch = target?.closest ? target.closest('#' + TOGGLE_ID) : (target?.id === TOGGLE_ID ? target : null);
    if (toggleMatch) {
      event.preventDefault?.();
      toggle({ restoreFocus: true });
      return;
    }
    const exitMatch = target?.closest ? target.closest('#' + EXIT_ID) : (target?.id === EXIT_ID ? target : null);
    if (exitMatch) {
      event.preventDefault?.();
      exit({ restoreFocus: true });
    }
  }

  function handleKeydown(event) {
    if (!active) return;
    if (event && event.key === 'Escape') {
      event.preventDefault?.();
      exit({ restoreFocus: true });
    }
  }

  function handleFullscreenChange() {
    if (active && enteredFullscreen && !document.fullscreenElement) {
      enteredFullscreen = false;
      exit({ fullscreen: false, restoreFocus: true });
    }
  }

  document.addEventListener('click', handleDocumentClick);
  document.addEventListener('keydown', handleKeydown);
  document.addEventListener('fullscreenchange', handleFullscreenChange);

  function initFromQuery() {
    try {
      const search = window.location && window.location.search ? window.location.search : '';
      if (!search) return;
      const params = new URLSearchParams(search);
      if (params.get('kiosk') === '1' || params.get('kiosk') === 'true') {
        enter({ fullscreen: false });
      }
    } catch (_err) {
      // Ignore malformed query strings.
    }
  }

  syncUi();
  initFromQuery();

  window.ArenaKioskMode = Object.freeze({
    isActive,
    enter,
    exit,
    toggle,
    reset
  });
})();
