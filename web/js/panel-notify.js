/* Issue #915: browser notifications and short in-panel toasts.
   Off until the user turns them on; the choice stays in this browser. Notifications go through
   a service worker without a fetch handler, because Chrome on Android refuses `new Notification()`.
   Callers pass only worker ids and fixed texts, never tokens or passwords. */
(() => {
  'use strict';

  const STORAGE_KEY = 'arena.panel-notify.enabled';
  const WORKER_URL = '/assets/panel-notify-sw.js';
  const ICON = '/apple-touch-icon.png';
  const TOAST_MS = 6000;

  function createNotifier(win, doc) {
    let registering = null;
    let broken = false;
    let toastNode = null;
    let toastTimer = null;
    const countdowns = new Map();

    function supported() {
      return Boolean(win.isSecureContext && win.Notification && win.navigator && win.navigator.serviceWorker);
    }
    function permission() {
      return supported() ? win.Notification.permission : 'denied';
    }
    function preferred() {
      try {
        return win.localStorage.getItem(STORAGE_KEY) === '1';
      } catch (_err) {
        return false;
      }
    }
    function remember(on) {
      try {
        win.localStorage.setItem(STORAGE_KEY, on ? '1' : '0');
        return true;
      } catch (_err) {
        return false;
      }
    }
    function isEnabled() {
      return !broken && permission() === 'granted' && preferred();
    }

    function activated(registration) {
      if (registration.active) return registration;
      const pending = registration.installing || registration.waiting;
      if (!pending) throw new Error('no service worker');
      return new Promise((resolve, reject) => {
        pending.addEventListener('statechange', () => {
          if (pending.state === 'activated') resolve(registration);
          else if (pending.state === 'redundant') reject(new Error('service worker rejected'));
        });
      });
    }
    function registration() {
      if (!registering) {
        registering = win.navigator.serviceWorker.register(WORKER_URL).then(activated);
        registering.catch(() => { registering = null; });
      }
      return registering;
    }

    // Resolves to false instead of throwing: a notification must never break the action it reports.
    async function show(title, options = {}) {
      if (!isEnabled()) return false;
      try {
        const target = await registration();
        const tag = options.tag || 'arena';
        if (options.onlyIfShown && !(await target.getNotifications({ tag })).length) return false;
        await target.showNotification(title, {
          body: options.body || '',
          tag,
          icon: ICON,
          lang: 'pl',
          renotify: !options.silent,
          silent: Boolean(options.silent),
          data: { url: win.location.pathname }
        });
        return true;
      } catch (_err) {
        return false;
      }
    }

    function toast(text) {
      if (!doc.body) return;
      if (!toastNode) {
        toastNode = doc.createElement('div');
        toastNode.className = 'panel-toast';
        toastNode.setAttribute('role', 'status');
        toastNode.setAttribute('popover', 'manual');
        doc.body.appendChild(toastNode);
      }
      // Shown again every time, so the toast lands above a dialog opened in the meantime.
      if (toastNode.showPopover) {
        if (toastNode.matches(':popover-open')) toastNode.hidePopover();
        toastNode.showPopover();
      }
      toastNode.textContent = text;
      win.clearTimeout(toastTimer);
      toastTimer = win.setTimeout(() => {
        toastNode.textContent = '';
        if (toastNode.hidePopover && toastNode.matches(':popover-open')) toastNode.hidePopover();
      }, TOAST_MS);
    }

    // One finished Admin action: always a toast, plus a notification when they are on.
    function action(key, workerId, text) {
      toast(text + ' · ' + workerId);
      return show(text, { body: 'Worker: ' + workerId, tag: 'arena-action-' + key + '-' + workerId });
    }

    // The update window: one notification, replaced in place without sound. A background tab may
    // tick late, so the text carries the end time too. Swiping it away stops the updates.
    async function countdown(workerId, expiresAt) {
      const tag = 'arena-window-' + workerId;
      const run = {};
      countdowns.set(tag, run);
      const until = new Date(expiresAt * 1000).toLocaleTimeString('pl-PL');
      const left = () => Math.max(0, Math.round(expiresAt - Date.now() / 1000));
      const body = () => 'Worker: ' + workerId + '\nZostało ' + left() + ' s, do ' + until + '.';
      const title = 'Zezwolono na aktualizację';
      toast(title + ' do ' + until + ' · ' + workerId);
      let shown = await show(title, { body: body(), tag });
      while (shown) {
        await new Promise(resolve => win.setTimeout(resolve, 1000));
        if (countdowns.get(tag) !== run) return;
        if (left() <= 0) {
          await show('Okno aktualizacji wygasło', {
            body: 'Worker: ' + workerId + '\nW razie potrzeby zezwól ponownie.', tag, silent: true, onlyIfShown: true
          });
          break;
        }
        shown = await show(title, { body: body(), tag, silent: true, onlyIfShown: true });
      }
      if (countdowns.get(tag) === run) countdowns.delete(tag);
    }

    // An operational alert (#659). The monitor drops muted alerts before they get here.
    function alert(entry) {
      const meta = entry.meta || {};
      const subject = meta.workerId || meta.tournamentId || meta.scope || '';
      return show(entry.title, { body: entry.detail, tag: 'arena-alert-' + entry.type + '-' + subject });
    }

    function render() {
      doc.querySelectorAll('[data-panel-notify]').forEach(button => {
        button.hidden = !supported();
        const blocked = permission() === 'denied';
        const on = isEnabled();
        button.disabled = blocked || broken;
        button.setAttribute('aria-pressed', on ? 'true' : 'false');
        button.textContent = blocked ? 'Powiadomienia zablokowane w przeglądarce'
          : broken ? 'Powiadomienia niedostępne'
            : on ? 'Wyłącz powiadomienia' : 'Włącz powiadomienia';
      });
    }

    async function enable() {
      if (!supported()) return false;
      if (permission() === 'default') await win.Notification.requestPermission();
      if (permission() === 'granted' && remember(true)) {
        if (!(await show('Powiadomienia włączone', { body: 'Panel Areny będzie je tu pokazywać.', tag: 'arena-setup' }))) {
          remember(false);
          broken = true;
        }
      }
      render();
      return isEnabled();
    }
    function disable() {
      remember(false);
      countdowns.clear();
      render();
    }

    doc.addEventListener('click', event => {
      const button = event.target && event.target.closest && event.target.closest('[data-panel-notify]');
      if (!button) return;
      if (isEnabled()) disable();
      else void enable();
    });
    win.addEventListener('storage', event => { if (event.key === STORAGE_KEY) render(); });
    render();

    return Object.freeze({ supported, isEnabled, enable, disable, show, toast, action, countdown, alert });
  }

  if (typeof window !== 'undefined' && typeof document !== 'undefined') {
    window.ArenaPanelNotify = createNotifier(window, document);
  }
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = { STORAGE_KEY, WORKER_URL, createNotifier };
  }
})();
