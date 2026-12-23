// ResQNet field PWA service worker.
//
// - App shell precached and versioned (bump VERSION on release).
// - Navigations: network-first, cached copy when offline.
// - Next.js build assets (/_next/static): cache-first (they are content-hashed).
// - Map tiles: stale-while-revalidate, capped at MAX_TILES; the app can ask us to prefetch the
//   tiles around an assigned incident ({type: "cache-tiles", urls}).
// - API calls and Socket.IO are NEVER cached: stale incident data is worse than an error.
//   Offline writes go through the IndexedDB outbox in the page (lib/outbox.ts).
const VERSION = "v3";
const SHELL = `resqnet-shell-${VERSION}`;
const STATIC = `resqnet-static-${VERSION}`;
const TILES = "resqnet-tiles";
const MAX_TILES = 1500;
const SHELL_URLS = ["/", "/login", "/user", "/responder", "/manifest.json", "/icon-192x192.png", "/icon-512x512.png"];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(SHELL).then((cache) => Promise.all(SHELL_URLS.map((u) => cache.add(u).catch(() => undefined)))),
  );
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) => Promise.all(keys.filter((k) => ![SHELL, STATIC, TILES].includes(k)).map((k) => caches.delete(k)))),
  );
  self.clients.claim();
});

function isTile(url) {
  return /tile\.openstreetmap\.org|basemaps\.cartocdn\.com|\/tiles\//.test(url.href);
}

async function trimTiles() {
  const cache = await caches.open(TILES);
  const keys = await cache.keys();
  for (let i = 0; i < keys.length - MAX_TILES; i++) await cache.delete(keys[i]);
}

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);

  if (url.pathname.startsWith("/api/") || url.pathname.startsWith("/socket.io") || url.pathname.startsWith("/uploads/")) {
    return; // network only
  }

  if (req.mode === "navigate") {
    event.respondWith(
      fetch(req)
        .then((res) => {
          const copy = res.clone();
          caches.open(SHELL).then((c) => c.put(req, copy));
          return res;
        })
        .catch(async () => (await caches.match(req)) || (await caches.match("/")) || Response.error()),
    );
    return;
  }

  if (url.pathname.startsWith("/_next/static/")) {
    event.respondWith(
      caches.match(req).then(
        (hit) =>
          hit ||
          fetch(req).then((res) => {
            const copy = res.clone();
            caches.open(STATIC).then((c) => c.put(req, copy));
            return res;
          }),
      ),
    );
    return;
  }

  if (isTile(url)) {
    event.respondWith(
      caches.open(TILES).then(async (cache) => {
        const hit = await cache.match(req);
        const network = fetch(req)
          .then((res) => {
            if (res.ok || res.type === "opaque") {
              cache.put(req, res.clone());
              trimTiles();
            }
            return res;
          })
          .catch(() => hit);
        return hit || network;
      }),
    );
  }
});

self.addEventListener("message", (event) => {
  const data = event.data || {};
  if (data.type === "cache-tiles" && Array.isArray(data.urls)) {
    event.waitUntil(
      caches.open(TILES).then(async (cache) => {
        for (const u of data.urls.slice(0, 400)) {
          if (!(await cache.match(u))) {
            try {
              const res = await fetch(u, { mode: "no-cors" });
              await cache.put(u, res);
            } catch (_) {
              /* offline: skip */
            }
          }
        }
        await trimTiles();
      }),
    );
  }
});

// Background Sync: wake the page so it flushes the outbox.
self.addEventListener("sync", (event) => {
  if (event.tag === "resqnet-outbox") {
    event.waitUntil(
      self.clients.matchAll({ includeUncontrolled: true }).then((clients) =>
        clients.forEach((c) => c.postMessage({ type: "flush-outbox" })),
      ),
    );
  }
});
