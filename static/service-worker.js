self.addEventListener("push", (event) => {
  let data = {};
  try {
    data = event.data ? event.data.json() : {};
  } catch (_) {
    data = {
      title: "Medicine Reminder",
      body: event.data ? event.data.text() : "Time to take medicine",
    };
  }

  const title = data.title || "Medicine Reminder";
  const options = {
    body: data.body || "Time to take medicine",
    icon: "/manifest.json",
    badge: "/manifest.json",
    tag: data.tag || "medicine-reminder",
    renotify: true,
    requireInteraction: true,
    data: { url: data.url || "/dashboard" },
  };

  event.waitUntil(self.registration.showNotification(title, options));
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const targetUrl = (event.notification.data && event.notification.data.url) || "/dashboard";

  event.waitUntil(
    clients.matchAll({ type: "window", includeUncontrolled: true }).then((clientList) => {
      for (const client of clientList) {
        if ("focus" in client) {
          client.navigate(targetUrl);
          return client.focus();
        }
      }
      if (clients.openWindow) {
        return clients.openWindow(targetUrl);
      }
    })
  );
});
