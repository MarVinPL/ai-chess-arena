/* Issue #915: only shows panel notifications and reopens the panel on tap.
   No fetch handler and no cache: it never touches panel traffic. */
'use strict';

self.addEventListener('install', () => self.skipWaiting());

self.addEventListener('notificationclick', event => {
  event.notification.close();
  const path = event.notification.data && event.notification.data.url === '/remote-workers' ? '/remote-workers' : '/';
  event.waitUntil(self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then(windows => {
    const open = windows.find(client => new URL(client.url).pathname === path);
    return open ? open.focus() : self.clients.openWindow(path);
  }));
});
