// Bump VERSION whenever any app file changes so phones pick up the new version.
const VERSION = 'v45';
const CACHE = `expenses-${VERSION}`;
const FILES = [
  './',
  'index.html',
  'styles.css',
  'app.js',
  'config.js',
  'manifest.webmanifest',
  'icons/icon-192.png',
  'icons/icon-512.png',
  'icons/icon-maskable-512.png',
  'icons/nova.png',
];

self.addEventListener('install', e => {
  // 'reload' = straight from the server: GitHub Pages lets browsers reuse files for 10 minutes, which saved old pages
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(FILES.map(f => new Request(f, { cache: 'reload' })))).then(() => self.skipWaiting()));
});

self.addEventListener('activate', e => {
  e.waitUntil(
    caches.keys()
      .then(keys => Promise.all(keys.filter(k => k.startsWith('expenses-') && k !== CACHE).map(k => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', e => {
  const url = new URL(e.request.url);
  // Only the app's own files are cached; Supabase calls always go to the network.
  if (e.request.method !== 'GET' || url.origin !== self.location.origin) return;
  if (e.request.mode === 'navigate') {
    e.respondWith(caches.match('index.html').then(r => r || fetch(e.request)));
    return;
  }
  e.respondWith(caches.match(e.request, { ignoreSearch: true }).then(r => r || fetch(e.request)));
});

/* ---------- Notifications: one per expense waiting for approval ----------
   The phone's launcher counts them, which puts the number on the app's icon. Both a push (supabase/push.sql) and the
   open app (tellPhone in app.js) send the full waiting list; this makes what the phone shows match it. */
const TAG = 'expense-';
const baht = n => `฿${Math.abs(n).toLocaleString('en-GB', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;

// changed: ids from a push. Only the newest of them makes a sound, however many arrive together.
async function showWaiting({ items, total, changed = [] }) {
  const shown = new Map((await self.registration.getNotifications()).filter(n => n.tag.startsWith(TAG)).map(n => [n.tag, n]));
  for (const x of [...items].reverse()) { // newest last, so it ends up on top
    const tag = TAG + x.id, loud = x.id === changed[0];
    const title = `${x.category} ${baht(x.amount)}${x.amount < 0 ? ' income' : ''}`;
    const body = `${[x.who, x.comment].filter(Boolean).join(' · ')}\n${total} awaiting approval`;
    const old = shown.get(tag);
    shown.delete(tag);
    if (!loud && old?.title === title && old.body === body) continue;
    await self.registration.showNotification(title, {
      tag, body, icon: 'icons/icon-192.png', timestamp: Date.parse(x.at) || Date.now(), renotify: loud, silent: !loud,
    });
  }
  shown.forEach(n => n.close()); // approved or deleted since
}
let showing = Promise.resolve(); // one at a time
const queueShow = list => (showing = showing.then(() => showWaiting(list)).catch(e => console.error(e)));

self.addEventListener('push', e => { if (e.data) e.waitUntil(queueShow(e.data.json())); });
self.addEventListener('message', e => { if (e.data?.type === 'waiting') e.waitUntil(queueShow(e.data)); });

self.addEventListener('notificationclick', e => {
  e.waitUntil((async () => {
    const [win] = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
    if (!win) return self.clients.openWindow('./?page=pending');
    win.postMessage({ type: 'open-pending' });
    return win.focus();
  })());
});
