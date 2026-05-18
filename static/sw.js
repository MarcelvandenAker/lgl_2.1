const CACHE_NAME = 'lgl-v1';
const OFFLINE_URL = '/offline';
const PRECACHE = [
    '/offline',
    '/static/style.css',
    '/static/lang.js',
    '/static/icons/lgl_icon-192.png',
    '/static/icons/lgl_icon-512.png',
];

// ── Install: precache statische assets ──────────────────────────────
self.addEventListener('install', event => {
    event.waitUntil(
        caches.open(CACHE_NAME)
            .then(cache => cache.addAll(PRECACHE))
            .then(() => self.skipWaiting())
    );
});

// ── Activate: oude caches opruimen ──────────────────────────────────
self.addEventListener('activate', event => {
    event.waitUntil(
        caches.keys().then(keys =>
            Promise.all(
                keys.filter(k => k !== CACHE_NAME).map(k => caches.delete(k))
            )
        ).then(() => self.clients.claim())
    );
});

// ── Fetch: network-first, offline fallback voor navigatie ────────────
self.addEventListener('fetch', event => {
    // Alleen GET requests
    if (event.request.method !== 'GET') return;

    const url = new URL(event.request.url);

    // API calls nooit cachen — laat door, geen fallback
    if (url.pathname.startsWith('/generate_route') ||
        url.pathname.startsWith('/api/') ||
        url.pathname.startsWith('/betalen') ||
        url.pathname.startsWith('/translations/')) {
        return;
    }

    // Statische assets: cache-first
    if (url.pathname.startsWith('/static/')) {
        event.respondWith(
            caches.match(event.request).then(cached => {
                return cached || fetch(event.request).then(response => {
                    const clone = response.clone();
                    caches.open(CACHE_NAME).then(cache => cache.put(event.request, clone));
                    return response;
                });
            })
        );
        return;
    }

    // Navigatie: network-first, fallback naar /offline
    if (event.request.mode === 'navigate') {
        event.respondWith(
            fetch(event.request).catch(() =>
                caches.match(OFFLINE_URL)
            )
        );
        return;
    }
});