const CACHE = "studio-v10";
const STATIC_ASSETS = new Set(["/icon-192.png", "/icon-512.png", "/apple-touch-icon.png", "/lenxiq.jpg"]);

self.addEventListener("install", (event) => {
  event.waitUntil(self.skipWaiting());
});

self.addEventListener("activate", (event) => {
  event.waitUntil((async () => {
    // Purge EVERY stale cache (previous versions and any legacy names) so a
    // deployed UI can never be masked by an old app-shell copy.
    const keys = await caches.keys();
    await Promise.all(keys.filter((key) => key !== CACHE).map((key) => caches.delete(key)));
    await self.clients.claim();
    const clients = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    for (const client of clients) client.postMessage({ type: "SW_ACTIVATED", cache: CACHE });
  })());
});

self.addEventListener("push", (event) => {
  let payload = {};
  try { payload = event.data ? event.data.json() : {}; } catch { payload = { body: event.data?.text() || "" }; }
  const alertId = String(payload.alert_id || "");
  event.waitUntil(self.registration.showNotification(String(payload.title || "Jarvis alert"), {
    body: String(payload.body || "Boss Lenchi, there is a Jarvis update."),
    icon: "/icon-192.png", badge: "/icon-192.png", tag: alertId || "jarvis-alert",
    renotify: Boolean(alertId), vibrate: [180, 80, 180], data: { alert_id: alertId, url: payload.url || "/?jarvisAlert=" + encodeURIComponent(alertId) },
  }));
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const url = new URL(String(event.notification.data?.url || "/"), self.location.origin).href;
  event.waitUntil(self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((clients) => {
    const existing = clients.find((client) => client.url.startsWith(self.location.origin));
    return existing ? existing.navigate(url).then(() => existing.focus()) : self.clients.openWindow(url);
  }));
});

// Network-first for page navigations and app chunks: the deployed UI is
// always fetched fresh after a Cloudflare deploy; the cache is used ONLY as
// an offline fallback. API traffic is never intercepted.
async function networkFirst(request) {
  const cache = await caches.open(CACHE);
  try {
    const response = await fetch(request);
    if (response.ok) await cache.put(request, response.clone());
    return response;
  } catch (error) {
    const cached = await cache.match(request, { ignoreSearch: true });
    if (cached) return cached;
    if (request.mode === "navigate") {
      const shell = await cache.match("/", { ignoreSearch: true });
      if (shell) return shell;
    }
    throw error;
  }
}

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET") return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  if (url.pathname.startsWith("/api/")) return;

  const isNavigation = request.mode === "navigate" || request.destination === "document";
  const isAppChunk = url.pathname.startsWith("/_next/")
    || ["script", "style", "worker"].includes(request.destination);

  if (isNavigation || isAppChunk) {
    event.respondWith(networkFirst(request));
    return;
  }

  if (STATIC_ASSETS.has(url.pathname)) {
    event.respondWith((async () => {
      const cache = await caches.open(CACHE);
      const existing = await cache.match(request);
      if (existing) return existing;
      const response = await fetch(request);
      if (response.ok) await cache.put(request, response.clone());
      return response;
    })());
  }
});
