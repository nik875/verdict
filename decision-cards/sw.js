// Pass-through worker: it exists only so the app can be installed to the home screen.
// It never serves a saved copy, so an unreachable server shows as an error instead of an old build,
// and it deletes the caches that earlier builds (decision-deck-v1..v5) left behind.
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', e => e.waitUntil(
  caches.keys().then(keys => Promise.all(keys.map(k => caches.delete(k)))).then(() => self.clients.claim())
));
self.addEventListener('fetch', e => {
  const path = new URL(e.request.url).pathname;
  // Leave the worker's own update check and the API to the browser, so an update is never answered by this worker.
  if (e.request.method !== 'GET' || path.startsWith('/api/') || path.endsWith('/sw.js')) return;
  e.respondWith(fetch(e.request, { cache: 'no-cache' }));
});

// Push: the server sends { title, body, card_id, kind, url }; tapping opens the deck on that card.
self.addEventListener('push', e => {
  let d = {};
  try { d = e.data ? e.data.json() : {}; } catch (_) { d = { title: e.data && e.data.text() }; }
  e.waitUntil(self.registration.showNotification(d.title || 'Decision Deck', {
    body: d.body || '', tag: d.card_id || d.kind || 'deck', icon: 'icon.svg', badge: 'icon.svg', data: { card: d.card_id || null },
  }));
});
self.addEventListener('notificationclick', e => {
  e.notification.close();
  const card = e.notification.data && e.notification.data.card;
  const url = card ? `./?card=${encodeURIComponent(card)}` : './';
  e.waitUntil(self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then(cs => {
    for (const c of cs) { c.postMessage({ type: 'open-card', card }); return c.focus(); }
    return self.clients.openWindow(url);
  }));
});
