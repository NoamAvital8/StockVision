(function () {
  "use strict";

  const button = document.querySelector("[data-enable-web-push]");
  const status = document.querySelector("[data-web-push-status]");
  if (!button) {
    return;
  }

  const isStandalone = window.matchMedia("(display-mode: standalone)").matches
    || window.navigator.standalone === true;
  const supported = "serviceWorker" in navigator
    && "PushManager" in window
    && "Notification" in window;

  if (!isStandalone || !supported) {
    button.hidden = true;
    if (status) {
      status.textContent = isStandalone
        ? "המכשיר אינו תומך בהתראות Web App."
        : "יש לפתוח את האתר כאפליקציה מותקנת כדי להפעיל התראות Web App.";
    }
    return;
  }

  function applicationServerKey(value) {
    const padding = "=".repeat((4 - value.length % 4) % 4);
    const normalized = (value + padding).replace(/-/g, "+").replace(/_/g, "/");
    const raw = window.atob(normalized);
    return Uint8Array.from(raw, (character) => character.charCodeAt(0));
  }

  button.addEventListener("click", async function () {
    button.disabled = true;
    if (status) {
      status.textContent = "מפעיל התראות...";
    }
    try {
      const permission = await Notification.requestPermission();
      if (permission !== "granted") {
        throw new Error("לא ניתן אישור להצגת התראות.");
      }
      const registration = await navigator.serviceWorker.register(
        button.dataset.serviceWorkerUrl,
        {scope: "/"},
      );
      let subscription = await registration.pushManager.getSubscription();
      if (!subscription) {
        subscription = await registration.pushManager.subscribe({
          userVisibleOnly: true,
          applicationServerKey: applicationServerKey(button.dataset.vapidPublicKey),
        });
      }
      const csrfToken = document.querySelector('input[name="csrf_token"]')?.value || "";
      const response = await fetch(button.dataset.subscriptionUrl, {
        method: "POST",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/json",
          "X-CSRFToken": csrfToken,
        },
        body: JSON.stringify({subscription: subscription.toJSON()}),
      });
      if (!response.ok) {
        throw new Error("שמירת ההרשאה נכשלה.");
      }
      window.location.reload();
    } catch (error) {
      if (status) {
        status.textContent = error instanceof Error ? error.message : "הפעלת ההתראות נכשלה.";
      }
      button.disabled = false;
    }
  });
})();
