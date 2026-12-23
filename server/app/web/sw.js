/* Help Me. : reçoit les notifications quand le tableau de bord est fermé. Aucune page n'est mise en cache. */
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));

self.addEventListener("push", (e) => {
  let m = {};
  try { m = e.data ? e.data.json() : {}; } catch { /* message illisible : on prévient quand même */ }
  e.waitUntil(self.registration.showNotification(m.title || "Help Me.", {
    body: m.body || "",
    icon: "/brand/logo/icon-192.png",
    tag: m.tag || undefined,
    renotify: !!m.tag,
    requireInteraction: m.kind === "help" || m.kind === "alert",
    data: { url: m.url || "/app" },
  }));
});

self.addEventListener("notificationclick", (e) => {
  e.notification.close();
  // toujours une page d'ici, quoi que contienne le message
  let url = new URL(e.notification.data?.url || "/app", self.location.origin);
  if (url.origin !== self.location.origin) url = new URL("/app", self.location.origin);
  e.waitUntil((async () => {
    const pages = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    const open = pages.find((c) => ["/", "/app"].includes(new URL(c.url).pathname));
    if (!open) return self.clients.openWindow(url.href);
    open.postMessage({ type: "open", hash: url.hash });
    return open.focus();
  })());
});
