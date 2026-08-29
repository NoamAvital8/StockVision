self.addEventListener("install", function () {
  self.skipWaiting();
});

self.addEventListener("activate", function (event) {
  event.waitUntil(self.clients.claim());
});

self.addEventListener("push", function (event) {
  let payload = {};
  try {
    payload = event.data ? event.data.json() : {};
  } catch (error) {
    payload = {body: event.data ? event.data.text() : ""};
  }
  const title = payload.title || "StockVision";
  event.waitUntil(self.registration.showNotification(title, {
    body: payload.body || "יש לך התראה חדשה.",
    icon: "/static/images/app-icon-192.png",
    badge: "/static/images/notification-badge-96.png",
    data: {url: payload.url || "/"},
    tag: payload.event_id ? `stockvision-${payload.event_id}` : undefined,
  }));
});

self.addEventListener("notificationclick", function (event) {
  event.notification.close();
  const requestedUrl = new URL(event.notification.data?.url || "/", self.location.origin);
  const targetUrl = requestedUrl.origin === self.location.origin
    ? requestedUrl.href
    : self.location.origin;
  event.waitUntil(clients.matchAll({type: "window", includeUncontrolled: true}).then((windows) => {
    for (const client of windows) {
      if (client.url === targetUrl && "focus" in client) {
        return client.focus();
      }
    }
    return clients.openWindow ? clients.openWindow(targetUrl) : undefined;
  }));
});
