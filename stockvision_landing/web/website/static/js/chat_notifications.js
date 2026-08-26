(function () {
  "use strict";

  const navLink = document.querySelector("[data-chat-nav]");
  const badge = document.querySelector("[data-chat-unread-badge]");
  if (!navLink || !badge || !navLink.dataset.unreadUrl) {
    return;
  }

  const toast = document.querySelector("[data-chat-toast]");
  const toastLink = toast && toast.querySelector("[data-chat-toast-link]");
  const toastTitle = toast && toast.querySelector("[data-chat-toast-title]");
  const toastBody = toast && toast.querySelector("[data-chat-toast-body]");
  const toastClose = toast && toast.querySelector("[data-chat-toast-close]");
  const normalDelay = 15000;
  let pollTimer = 0;
  let toastTimer = 0;
  let requestInFlight = false;
  let pollingStopped = false;
  let initialized = false;
  let previousUnreadCount = 0;
  let newestUnreadMessageId = 0;
  let consecutiveFailures = 0;

  function boundedUnreadCount(value) {
    const parsed = Number(value);
    if (!Number.isSafeInteger(parsed) || parsed < 0) {
      return 0;
    }
    return Math.min(parsed, 9999);
  }

  function positiveMessageId(value) {
    const parsed = Number(value);
    return Number.isSafeInteger(parsed) && parsed > 0 ? parsed : 0;
  }

  function updateBadge(count) {
    badge.textContent = count > 99 ? "99+" : String(count);
    badge.hidden = count === 0;
    badge.setAttribute(
      "aria-label",
      count === 0 ? "אין הודעות שלא נקראו" : `${count} הודעות שלא נקראו`,
    );
  }

  function safeChatUrl(candidate) {
    if (typeof candidate !== "string" || !candidate) {
      return navLink.href;
    }
    try {
      const parsed = new URL(candidate, window.location.origin);
      if (
        parsed.origin === window.location.origin
        && (parsed.pathname === "/chat" || parsed.pathname.startsWith("/chat/"))
      ) {
        return parsed.href;
      }
    } catch (error) {
      return navLink.href;
    }
    return navLink.href;
  }

  function hideToast() {
    if (!toast) {
      return;
    }
    window.clearTimeout(toastTimer);
    toast.hidden = true;
  }

  function showToast(payload) {
    if (!toast || !toastLink || !toastTitle || !toastBody) {
      return;
    }
    const latest = payload.latest_message && typeof payload.latest_message === "object"
      ? payload.latest_message
      : {};
    const sender = typeof latest.sender_username === "string"
      ? latest.sender_username
      : (
        typeof payload.sender_username === "string"
          ? payload.sender_username
          : (typeof payload.latest_sender === "string" ? payload.latest_sender : "")
      );
    const target = latest.target_url || latest.conversation_url
      || payload.target_url || payload.conversation_url;

    toastTitle.textContent = sender ? `הודעה חדשה מאת ${sender}` : "הודעה חדשה בצ׳אט";
    toastBody.textContent = "התקבלה הודעה פרטית חדשה.";
    toastLink.href = safeChatUrl(target);
    toast.hidden = false;
    window.clearTimeout(toastTimer);
    toastTimer = window.setTimeout(hideToast, 9000);
  }

  function nextDelay() {
    if (consecutiveFailures === 0) {
      return normalDelay;
    }
    return Math.min(60000, normalDelay * (2 ** Math.min(consecutiveFailures, 2)));
  }

  function schedulePoll(delay) {
    window.clearTimeout(pollTimer);
    if (pollingStopped || document.visibilityState !== "visible") {
      return;
    }
    pollTimer = window.setTimeout(pollUnread, Math.max(0, delay));
  }

  async function pollUnread() {
    if (requestInFlight || document.visibilityState !== "visible" || !navigator.onLine) {
      schedulePoll(normalDelay);
      return;
    }
    requestInFlight = true;
    const controller = new AbortController();
    const timeout = window.setTimeout(function () {
      controller.abort();
    }, 8000);
    try {
      const response = await fetch(navLink.dataset.unreadUrl, {
        method: "GET",
        credentials: "same-origin",
        cache: "no-store",
        headers: {Accept: "application/json"},
        signal: controller.signal,
      });
      if (response.redirected || response.status === 401 || response.status === 403) {
        pollingStopped = true;
        window.clearTimeout(pollTimer);
        return;
      }
      if (!response.ok) {
        throw new Error(`Unread request failed with ${response.status}`);
      }
      const payload = await response.json();
      const count = boundedUnreadCount(payload.unread_count ?? payload.count);
      const newestMessageId = positiveMessageId(payload.newest_message_id);
      updateBadge(count);
      if (
        initialized
        && (
          newestMessageId > newestUnreadMessageId
          || count > previousUnreadCount
        )
      ) {
        showToast(payload);
      }
      newestUnreadMessageId = Math.max(
        newestUnreadMessageId,
        newestMessageId,
      );
      previousUnreadCount = count;
      initialized = true;
      consecutiveFailures = 0;
    } catch (error) {
      consecutiveFailures += 1;
    } finally {
      window.clearTimeout(timeout);
      requestInFlight = false;
      schedulePoll(nextDelay());
    }
  }

  if (toastClose) {
    toastClose.addEventListener("click", hideToast);
  }
  document.addEventListener("visibilitychange", function () {
    if (document.visibilityState === "visible") {
      schedulePoll(0);
    } else {
      window.clearTimeout(pollTimer);
    }
  });
  window.addEventListener("online", function () {
    schedulePoll(0);
  });
  window.addEventListener("stockvision:chat-read", function () {
    schedulePoll(0);
  });
  window.addEventListener("pagehide", function () {
    window.clearTimeout(pollTimer);
    window.clearTimeout(toastTimer);
  });

  updateBadge(0);
  schedulePoll(0);
})();
