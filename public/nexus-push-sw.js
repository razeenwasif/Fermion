// Fermion push (src/lib/push.ts): shows the notifications the coordinator pushes through
// Firebase Cloud Messaging, and opens Fermion at the run, sweep or Fleet when you click
// one. Its scope (/nexus-push/) covers no page, so it never touches how the app loads.

self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', (event) => event.waitUntil(self.clients.claim()));

self.addEventListener('push', (event) => {
  let payload = {};
  try { payload = event.data ? event.data.json() : {}; } catch (e) { payload = {}; }
  const n = payload.notification || {};
  const d = payload.data || {};
  const title = n.title || d.title || 'Fermion';
  const link = (payload.fcmOptions && payload.fcmOptions.link) || d.link || '/';
  event.waitUntil(self.registration.showNotification(title, {
    body: n.body || d.body || '',
    icon: '/icon-192.png',
    badge: '/icon-192.png',
    tag: n.tag || title.slice(0, 64),
    data: { link },
  }));
});

self.addEventListener('notificationclick', (event) => {
  event.notification.close();
  const link = new URL((event.notification.data && event.notification.data.link) || '/', self.location.origin).href;
  event.waitUntil((async () => {
    const open = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
    for (const c of open) {
      if (new URL(c.url).origin === self.location.origin && 'navigate' in c) {
        await c.focus();
        return c.navigate(link);
      }
    }
    return self.clients.openWindow(link);
  })());
});
