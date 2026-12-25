// shows trip alerts and opens them. it never handles fetches, so it can't serve an old page

self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));

self.addEventListener("push", (event) => {
  let notice = {};
  try {
    notice = event.data?.json() ?? {};
  } catch {
    // browsers may drop a subscription that receives a push and shows nothing
  }
  const { title = "Traein", body = "One of your trips has changed.", data } = notice;
  event.waitUntil(
    self.registration.showNotification(title, { body, data, icon: "/favicon.svg", lang: "en-IE" }),
  );
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const { mode, from, to } = event.notification.data ?? {};
  const params = new URLSearchParams(mode === "bus" ? { mode } : {});
  if (from && to) {
    params.set("from", from);
    params.set("to", to);
    params.set("alert", "1");
  }
  const url = `/trip?${params}`;
  event.waitUntil(
    (async () => {
      const [open] = await self.clients.matchAll({ type: "window" });
      try {
        await open.focus();
        await open.navigate(url);
      } catch {
        await self.clients.openWindow(url);
      }
    })(),
  );
});
