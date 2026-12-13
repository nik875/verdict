// Pass-through worker: it exists only so the app can be installed to the home screen.
// It never serves a saved copy, so an unreachable server shows as an error instead of an old build,
// and it deletes the caches that earlier builds (decision-deck-v1..v5) left behind.
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', e => e.waitUntil(
  caches.keys().then(keys => Promise.all(keys.map(k => caches.delete(k)))).then(() => self.clients.claim())
));
self.addEventListener('fetch', e => {
  if (e.request.method !== 'GET') return;
  e.respondWith(fetch(e.request, { cache: 'no-cache' }));
});
