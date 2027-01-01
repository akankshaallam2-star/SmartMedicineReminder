const CACHE_NAME = "smart-medicine-reminder-v2";

self.addEventListener("install", (event) => {
  event.waitUntil(self.skipWaiting());
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) =>
        Promise.all(
          keys
            .filter((key) => key !== CACHE_NAME)
            .map((key) => caches.delete(key))
        )
      )
      .then(() => self.clients.claim())
  );
});

self.addEventListener("push", (event) => {
  let data = {
    title: "Medicine Reminder",
    body: "Time to take your medicine!",
    url: "/dashboard",
    medicine_id: null,
    tag: "medicine-reminder",
  };

  if (event.data) {
    try {
      const parsed = event.data.json();
      data = {
        title: parsed.title || data.title,
        body: parsed.body || data.body,
        url: parsed.url || data.url,
        medicine_id: parsed.medicine_id ?? null,
        tag:
          parsed.tag ||
          (parsed.medicine_id ? `med-${parsed.medicine_id}` : "medicine-reminder"),
      };
    } catch (_) {
      const text = event.data.text();
      if (text) {
        data.body = text;
      }
    }
  }

  const options = {
    body: data.body,
    data: {
      url: data.url,
      medicine_id: data.medicine_id,
    },
    requireInteraction: true,
    silent: false,
    vibrate: [200, 100, 200],
    tag: data.tag,
    renotify: true,
    actions: [
      { action: "taken", title: "Taken" },
      { action: "not_taken", title: "Not Taken" },
    ],
  };

  event.waitUntil(self.registration.showNotification(data.title, options));
});

async function notifyClients(message) {
  const clientList = await clients.matchAll({
    type: "window",
    includeUncontrolled: true,
  });
  for (const client of clientList) {
    client.postMessage(message);
  }
}

self.addEventListener("notificationclick", (event) => {
  const notifData = event.notification.data || {};
  const targetUrl = notifData.url || "/dashboard";
  const medicineId = notifData.medicine_id;

  event.notification.close();

  if (
    (event.action === "taken" || event.action === "not_taken") &&
    medicineId
  ) {
    const status = event.action === "taken" ? "taken" : "not_taken";
    event.waitUntil(
      fetch(`/api/medicines/${medicineId}/status`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "include",
        body: JSON.stringify({ status }),
      })
        .catch(() => null)
        .then(() =>
          notifyClients({
            type: "MEDICINE_STATUS",
            id: medicineId,
            status,
          })
        )
    );
    return;
  }

  event.waitUntil(
    clients
      .matchAll({ type: "window", includeUncontrolled: true })
      .then((clientList) => {
        for (const client of clientList) {
          if ("focus" in client) {
            if ("navigate" in client) {
              client.navigate(targetUrl);
            }
            return client.focus();
          }
        }
        if (clients.openWindow) {
          return clients.openWindow(targetUrl);
        }
      })
  );
});
