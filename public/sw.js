const CACHE = "studio-v6";
const ASSETS = new Set(["/icon-192.png", "/icon-512.png", "/apple-touch-icon.png", "/lenxiq.jpg"]);

self.addEventListener("install", (event) => {
  event.waitUntil(self.skipWaiting());
});
self.addEventListener("activate", (event) => {
  event.waitUntil(caches.keys().then((keys) => Promise.all(
    keys.filter((key) => key.startsWith("studio-") && key !== CACHE).map((key) => caches.delete(key)),
  )).then(() => self.clients.claim()));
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
self.addEventListener("fetch", (event) => {
  const request = event.request;
  const url = new URL(request.url);
  if (request.method !== "GET" || url.origin !== self.location.origin || !ASSETS.has(url.pathname)) return;
  event.respondWith((async () => {
    const cache = await caches.open(CACHE);
    const existing = await cache.match(request);
    if (existing) return existing;
    const response = await fetch(request);
    if (response.ok) await cache.put(request, response.clone());
    return response;
  })());
});
