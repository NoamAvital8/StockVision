(function () {
  "use strict";

  const toast = document.querySelector("[data-forum-notification-toast]");
  if (!toast || !toast.dataset.feedUrl) {
    return;
  }
  const link = toast.querySelector("[data-forum-notification-link]");
  const title = toast.querySelector("[data-forum-notification-title]");
  const message = toast.querySelector("[data-forum-notification-message]");
  const close = toast.querySelector("[data-forum-notification-close]");
  const normalDelay = 10000;
  let cursor = 0;
  let initialized = false;
  let inFlight = false;
  let stopped = false;
  let failureCount = 0;
  let pollTimer = 0;
  let toastTimer = 0;

  function safeForumUrl(candidate) {
    try {
      const parsed = new URL(candidate, window.location.origin);
      if (parsed.origin === window.location.origin && parsed.pathname.startsWith("/forum/")) {
        return parsed.href;
      }
    } catch (error) {
      return "/forum/";
    }
    return "/forum/";
  }

  function hideToast() {
    window.clearTimeout(toastTimer);
    toast.hidden = true;
  }

  function showToast(event) {
    title.textContent = typeof event.title === "string" ? event.title : "תגובה חדשה בפורום";
    message.textContent = typeof event.message === "string" ? event.message : "מישהו הגיב לתוכן שלכם.";
    link.href = safeForumUrl(event.target_url);
    toast.hidden = false;
    window.clearTimeout(toastTimer);
    toastTimer = window.setTimeout(hideToast, 9000);
  }

  function schedule(delay) {
    window.clearTimeout(pollTimer);
    if (!stopped && document.visibilityState === "visible") {
      pollTimer = window.setTimeout(poll, Math.max(0, delay));
    }
  }

  async function poll() {
    if (inFlight || !navigator.onLine || document.visibilityState !== "visible") {
      schedule(normalDelay);
      return;
    }
    inFlight = true;
    const controller = new AbortController();
    const timeout = window.setTimeout(function () { controller.abort(); }, 8000);
    try {
      const url = new URL(toast.dataset.feedUrl, window.location.origin);
      url.searchParams.set("after_id", String(cursor));
      const response = await fetch(url, {
        credentials: "same-origin",
        cache: "no-store",
        headers: {Accept: "application/json"},
        signal: controller.signal,
      });
      if (response.redirected || response.status === 401 || response.status === 403) {
        stopped = true;
        return;
      }
      if (!response.ok) {
        throw new Error(`Forum notification request failed with ${response.status}`);
      }
      const payload = await response.json();
      const events = Array.isArray(payload.events) ? payload.events : [];
      const nextCursor = Number(payload.next_after_id);
      if (Number.isSafeInteger(nextCursor) && nextCursor >= cursor) {
        cursor = nextCursor;
      }
      if (initialized && events.length) {
        showToast(events[events.length - 1]);
      }
      initialized = true;
      failureCount = 0;
    } catch (error) {
      failureCount += 1;
    } finally {
      window.clearTimeout(timeout);
      inFlight = false;
      schedule(Math.min(60000, normalDelay * (2 ** Math.min(failureCount, 2))));
    }
  }

  if (close) {
    close.addEventListener("click", hideToast);
  }
  document.addEventListener("visibilitychange", function () {
    if (document.visibilityState === "visible") {
      schedule(0);
    } else {
      window.clearTimeout(pollTimer);
    }
  });
  window.addEventListener("online", function () { schedule(0); });
  window.addEventListener("pagehide", function () {
    window.clearTimeout(pollTimer);
    window.clearTimeout(toastTimer);
  });
  schedule(0);
})();
