(function () {
  "use strict";

  const app = document.querySelector("[data-chat-app]");
  if (!app) {
    return;
  }

  const searchInput = app.querySelector("[data-chat-contact-search]");
  const searchEmpty = app.querySelector("[data-chat-search-empty]");
  const contactResults = app.querySelector("[data-chat-contact-results]");
  const initialContactsEmpty = app.querySelector("[data-chat-initial-contacts-empty]");
  const initialContactNodes = contactResults
    ? Array.from(contactResults.children, function (node) {
      return node.cloneNode(true);
    })
    : [];
  let contactSearchTimer = 0;
  let contactSearchController = null;

  function currentContacts() {
    return Array.from(app.querySelectorAll("[data-chat-contact]"));
  }

  function filterContacts() {
    if (!searchInput) {
      return;
    }
    const query = searchInput.value.trim().toLocaleLowerCase("he");
    let visibleCount = 0;
    currentContacts().forEach(function (contact) {
      const name = (contact.dataset.contactName || "").toLocaleLowerCase("he");
      const visible = !query || name.includes(query);
      contact.hidden = !visible;
      if (visible) {
        visibleCount += 1;
      }
    });
    if (searchEmpty) {
      searchEmpty.hidden = visibleCount !== 0;
    }
  }

  function restoreInitialContacts() {
    if (!contactResults) {
      return;
    }
    contactResults.replaceChildren(...initialContactNodes.map(function (node) {
      return node.cloneNode(true);
    }));
  }

  function safeConversationUrl(candidate) {
    if (typeof candidate !== "string" || !candidate) {
      return "";
    }
    try {
      const parsed = new URL(candidate, window.location.origin);
      if (
        parsed.origin === window.location.origin
        && /^\/chat\/with\/[1-9]\d*$/.test(parsed.pathname)
      ) {
        return parsed.href;
      }
    } catch (error) {
      return "";
    }
    return "";
  }

  function remoteContactElement(contact) {
    if (!contact || typeof contact !== "object" || typeof contact.username !== "string") {
      return null;
    }
    const username = contact.username.trim();
    const contactId = positiveInteger(contact.id);
    const target = safeConversationUrl(contact.conversation_url);
    if (!contactId || !username || username.length > 30 || !target) {
      return null;
    }
    const link = document.createElement("a");
    const avatar = document.createElement("span");
    const name = document.createElement("strong");
    link.className = "chat-contact chat-contact-compact";
    link.href = target;
    link.dataset.chatContact = "";
    link.dataset.contactName = username.toLocaleLowerCase("he");
    link.dataset.userId = String(contactId);
    avatar.className = "chat-avatar";
    avatar.setAttribute("aria-hidden", "true");
    avatar.textContent = username.slice(0, 1).toLocaleUpperCase("he");
    name.textContent = username;
    link.append(avatar, name);
    return link;
  }

  async function searchRemoteContacts(query) {
    if (!contactResults || !app.dataset.contactSearchUrl || query.length < 2) {
      return;
    }
    if (contactSearchController) {
      contactSearchController.abort();
    }
    contactSearchController = new AbortController();
    const url = new URL(app.dataset.contactSearchUrl, window.location.origin);
    url.searchParams.set("q", query);
    try {
      const response = await fetch(url.href, {
        method: "GET",
        credentials: "same-origin",
        cache: "no-store",
        headers: {Accept: "application/json"},
        signal: contactSearchController.signal,
      });
      if (!response.ok) {
        return;
      }
      const payload = await response.json();
      if (searchInput.value.trim().toLocaleLowerCase("he") !== query) {
        return;
      }
      const remoteContacts = Array.isArray(payload.contacts) ? payload.contacts.slice(0, 20) : [];
      const elements = remoteContacts.map(remoteContactElement).filter(Boolean);
      contactResults.replaceChildren(...elements);
      if (initialContactsEmpty) {
        initialContactsEmpty.hidden = true;
      }
      filterContacts();
    } catch (error) {
      if (error && error.name === "AbortError") {
        return;
      }
    }
  }

  function queueContactSearch() {
    window.clearTimeout(contactSearchTimer);
    if (contactSearchController) {
      contactSearchController.abort();
      contactSearchController = null;
    }
    restoreInitialContacts();
    filterContacts();
    const query = searchInput.value.trim().toLocaleLowerCase("he");
    if (initialContactsEmpty) {
      initialContactsEmpty.hidden = Boolean(query) || initialContactNodes.length !== 0;
    }
    if (query.length >= 2) {
      contactSearchTimer = window.setTimeout(function () {
        searchRemoteContacts(query);
      }, 250);
    }
  }

  if (searchInput) {
    searchInput.addEventListener("input", queueContactSearch);
  }

  const form = app.querySelector("[data-chat-compose]");
  const messageLog = app.querySelector("[data-chat-message-log]");
  if (!form || !messageLog || !app.dataset.feedUrl || !app.dataset.sendUrl) {
    return;
  }

  const bodyInput = form.querySelector("[data-chat-body]");
  const csrfInput = form.querySelector("[data-chat-csrf-token]");
  const clientTokenInput = form.querySelector("[data-chat-client-token]");
  const imageInput = form.querySelector("[data-chat-image]");
  const videoInput = form.querySelector("[data-chat-video]");
  const removeAttachmentButton = form.querySelector("[data-chat-remove-attachment]");
  const characterCount = form.querySelector("[data-chat-character-count]");
  const status = form.querySelector("[data-chat-status]");
  const sendButton = form.querySelector("[data-chat-send]");
  const loadOlderButton = app.querySelector("[data-chat-load-older]");
  const newMessagesButton = app.querySelector("[data-chat-new-messages]");
  const emptyHistory = app.querySelector("[data-chat-empty-history]");
  const messageTemplate = app.querySelector("[data-chat-message-template]");
  const currentUserId = positiveInteger(app.dataset.currentUserId);
  const normalPollDelay = 2000;
  let latestMessageId = positiveInteger(app.dataset.latestMessageId);
  let oldestMessageId = positiveInteger(app.dataset.oldestMessageId);
  let pollTimer = 0;
  let pollInFlight = false;
  let pollingStopped = false;
  let loadingOlder = false;
  let markingRead = false;
  let markReadQueued = false;
  let consecutivePollFailures = 0;

  function positiveInteger(value) {
    const parsed = Number(value);
    return Number.isSafeInteger(parsed) && parsed > 0 ? parsed : 0;
  }

  function newClientToken() {
    if (window.crypto && typeof window.crypto.randomUUID === "function") {
      return window.crypto.randomUUID();
    }
    const bytes = new Uint8Array(16);
    if (window.crypto && typeof window.crypto.getRandomValues === "function") {
      window.crypto.getRandomValues(bytes);
    } else {
      for (let index = 0; index < bytes.length; index += 1) {
        bytes[index] = Math.floor(Math.random() * 256);
      }
    }
    bytes[6] = (bytes[6] & 0x0f) | 0x40;
    bytes[8] = (bytes[8] & 0x3f) | 0x80;
    const hex = Array.from(bytes, function (byte) {
      return byte.toString(16).padStart(2, "0");
    }).join("");
    return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
  }

  function ensureClientToken() {
    if (clientTokenInput && !clientTokenInput.value) {
      clientTokenInput.value = newClientToken();
    }
  }

  function setStatus(message, state) {
    if (!status) {
      return;
    }
    status.textContent = message || "";
    if (state) {
      status.dataset.state = state;
    } else {
      delete status.dataset.state;
    }
  }

  function updateCharacterCount() {
    if (!bodyInput || !characterCount) {
      return;
    }
    characterCount.textContent = `${bodyInput.value.length} / ${bodyInput.maxLength}`;
  }

  function selectedFile(input) {
    return input && input.files && input.files.length ? input.files[0] : null;
  }

  function clearAttachments() {
    if (imageInput) {
      imageInput.value = "";
    }
    if (videoInput) {
      videoInput.value = "";
    }
    if (removeAttachmentButton) {
      removeAttachmentButton.hidden = true;
    }
  }

  function validateSelectedAttachment(input, otherInput, kind) {
    const file = selectedFile(input);
    if (!file) {
      if (removeAttachmentButton) {
        removeAttachmentButton.hidden = !selectedFile(otherInput);
      }
      return true;
    }
    const maxBytes = Number(input.dataset.maxBytes || "0");
    const allowedType = kind === "image"
      ? new Set(["image/png", "image/jpeg", "image/gif", "image/webp"])
      : new Set(["video/mp4"]);
    if (!allowedType.has(file.type)) {
      input.value = "";
      if (removeAttachmentButton) {
        removeAttachmentButton.hidden = !selectedFile(otherInput);
      }
      setStatus(
        kind === "image" ? "ניתן לצרף תמונת PNG, JPG, GIF או WEBP בלבד." : "ניתן לצרף וידאו MP4 בלבד.",
        "error",
      );
      return false;
    }
    if (!Number.isSafeInteger(maxBytes) || maxBytes <= 0 || file.size > maxBytes) {
      input.value = "";
      if (removeAttachmentButton) {
        removeAttachmentButton.hidden = !selectedFile(otherInput);
      }
      setStatus("הקובץ גדול מהמגבלה המותרת.", "error");
      return false;
    }
    if (otherInput) {
      otherInput.value = "";
    }
    if (removeAttachmentButton) {
      removeAttachmentButton.hidden = false;
    }
    setStatus(`נבחר הקובץ ${file.name}.`, "success");
    return true;
  }

  function isNearBottom() {
    return messageLog.scrollHeight - messageLog.scrollTop - messageLog.clientHeight < 120;
  }

  function scrollToBottom(behavior) {
    messageLog.scrollTo({
      top: messageLog.scrollHeight,
      behavior: behavior || "auto",
    });
    if (newMessagesButton) {
      newMessagesButton.hidden = true;
    }
  }

  function safeMediaUrl(candidate, messageId) {
    let value = candidate;
    if (typeof value !== "string" || !value) {
      const base = app.dataset.mediaUrlBase || "";
      value = base.replace(/0(?:\?.*)?$/, String(messageId));
    }
    try {
      const parsed = new URL(value, window.location.origin);
      if (
        parsed.origin === window.location.origin
        && /^\/chat\/media\/[1-9]\d*$/.test(parsed.pathname)
      ) {
        return parsed.href;
      }
    } catch (error) {
      return "";
    }
    return "";
  }

  function normalizedTimestamp(value) {
    if (typeof value !== "string" || !value) {
      return "";
    }
    if (/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?$/.test(value)) {
      return `${value}Z`;
    }
    return value;
  }

  function displayTimestamp(message) {
    const supplied = message.created_at_display || message.created_at_label;
    if (typeof supplied === "string" && supplied) {
      return supplied;
    }
    const isoValue = normalizedTimestamp(message.created_at || message.timestamp);
    const parsed = new Date(isoValue);
    if (!isoValue || Number.isNaN(parsed.getTime())) {
      return "עכשיו";
    }
    return new Intl.DateTimeFormat("he-IL", {
      timeZone: "Asia/Jerusalem",
      day: "2-digit",
      month: "2-digit",
      year: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    }).format(parsed);
  }

  function messageIsMine(message) {
    if (typeof message.is_mine === "boolean") {
      return message.is_mine;
    }
    const senderId = positiveInteger(message.sender_id || (message.sender && message.sender.id));
    return senderId !== 0 && senderId === currentUserId;
  }

  function messageMedia(message, messageId) {
    let type = message.media_type || message.attachment_type || "";
    if (!type && (message.image_url || message.image_filename)) {
      type = "image";
    }
    if (!type && (message.video_url || message.video_filename)) {
      type = "video";
    }
    if (type !== "image" && type !== "video") {
      return null;
    }
    const candidate = type === "image"
      ? (message.image_url || message.media_url || message.attachment_url)
      : (message.video_url || message.media_url || message.attachment_url);
    const url = safeMediaUrl(candidate, messageId);
    return url ? {type: type, url: url} : null;
  }

  function buildMessageElement(message) {
    if (!messageTemplate || !message || typeof message !== "object") {
      return null;
    }
    const messageId = positiveInteger(message.id);
    if (!messageId || messageLog.querySelector(`[data-message-id="${messageId}"]`)) {
      return null;
    }
    const fragment = messageTemplate.content.cloneNode(true);
    const article = fragment.querySelector("[data-chat-message]");
    const author = fragment.querySelector("[data-chat-message-author]");
    const body = fragment.querySelector("[data-chat-message-body]");
    const mediaRoot = fragment.querySelector("[data-chat-message-media]");
    const time = fragment.querySelector("[data-chat-message-time]");
    const expires = fragment.querySelector("[data-chat-message-expires]");
    const read = fragment.querySelector("[data-chat-message-read]");
    const deleteRoot = fragment.querySelector("[data-chat-message-delete]");
    if (!article || !author || !body || !mediaRoot || !time || !expires || !read || !deleteRoot) {
      return null;
    }

    const mine = messageIsMine(message);
    article.id = `message-${messageId}`;
    article.dataset.messageId = String(messageId);
    article.classList.add(mine ? "chat-message-mine" : "chat-message-theirs");
    const senderName = typeof message.sender_username === "string"
      ? message.sender_username
      : (message.sender && typeof message.sender.username === "string" ? message.sender.username : "המשתמש");
    author.textContent = mine ? "את/ה" : senderName;
    body.textContent = typeof message.body === "string" ? message.body : "";

    const media = messageMedia(message, messageId);
    if (media && media.type === "image") {
      const link = document.createElement("a");
      const image = document.createElement("img");
      link.className = "chat-media-link";
      link.href = media.url;
      link.target = "_blank";
      link.rel = "noopener";
      image.src = media.url;
      image.alt = "תמונה שצורפה להודעה";
      image.loading = "lazy";
      link.appendChild(image);
      mediaRoot.appendChild(link);
    } else if (media && media.type === "video") {
      const video = document.createElement("video");
      const source = document.createElement("source");
      video.className = "chat-message-video";
      video.controls = true;
      video.playsInline = true;
      video.preload = "metadata";
      source.src = media.url;
      source.type = "video/mp4";
      video.appendChild(source);
      mediaRoot.appendChild(video);
    }

    const isoValue = normalizedTimestamp(message.created_at || message.timestamp);
    if (isoValue) {
      time.dateTime = isoValue;
    }
    time.textContent = displayTimestamp(message);
    if (message.expires_at) {
      expires.textContent = `תימחק: ${displayTimestamp({created_at: message.expires_at})}`;
      expires.hidden = false;
    }
    read.hidden = app.dataset.selfChat === "true" || !(mine && message.read_at);
    if (app.dataset.selfChat === "true" && typeof message.delete_url === "string") {
      const deleteForm = document.createElement("form");
      const csrf = document.createElement("input");
      const button = document.createElement("button");
      deleteForm.method = "post";
      deleteForm.action = message.delete_url;
      csrf.type = "hidden";
      csrf.name = "csrf_token";
      csrf.value = csrfInput ? csrfInput.value : "";
      button.type = "submit";
      button.className = "chat-message-delete";
      button.textContent = "מחיקה";
      button.setAttribute("aria-label", "מחיקת ההודעה לצמיתות");
      deleteForm.append(csrf, button);
      deleteRoot.appendChild(deleteForm);
    }
    return article;
  }

  function extractMessages(payload) {
    if (Array.isArray(payload)) {
      return payload;
    }
    if (payload && Array.isArray(payload.messages)) {
      return payload.messages;
    }
    if (payload && payload.message && typeof payload.message === "object") {
      return [payload.message];
    }
    if (payload && positiveInteger(payload.id)) {
      return [payload];
    }
    return [];
  }

  function insertMessages(messages, mode) {
    const sorted = messages.slice().sort(function (left, right) {
      return positiveInteger(left.id) - positiveInteger(right.id);
    });
    const wasNearBottom = isNearBottom();
    const previousScrollHeight = messageLog.scrollHeight;
    const initialFirstMessage = messageLog.querySelector("[data-chat-message]");
    const fragment = document.createDocumentFragment();
    let inserted = 0;
    let insertedIncoming = false;
    let insertedIncomingCount = 0;
    let insertedMine = false;

    sorted.forEach(function (message) {
      const element = buildMessageElement(message);
      if (!element) {
        return;
      }
      const messageId = positiveInteger(message.id);
      latestMessageId = Math.max(latestMessageId, messageId);
      oldestMessageId = oldestMessageId ? Math.min(oldestMessageId, messageId) : messageId;
      const mine = messageIsMine(message);
      insertedMine = insertedMine || mine;
      insertedIncoming = insertedIncoming || !mine;
      if (!mine) {
        insertedIncomingCount += 1;
      }
      fragment.appendChild(element);
      inserted += 1;
    });

    if (!inserted) {
      return {count: 0, incoming: false};
    }
    if (mode === "prepend" && initialFirstMessage) {
      messageLog.insertBefore(fragment, initialFirstMessage);
      messageLog.scrollTop += messageLog.scrollHeight - previousScrollHeight;
    } else {
      messageLog.appendChild(fragment);
      if (wasNearBottom || insertedMine) {
        scrollToBottom(insertedMine ? "smooth" : "auto");
      } else if (newMessagesButton) {
        newMessagesButton.hidden = false;
      }
    }
    if (emptyHistory) {
      emptyHistory.hidden = true;
    }
    app.dataset.latestMessageId = String(latestMessageId);
    app.dataset.oldestMessageId = String(oldestMessageId);
    return {
      count: inserted,
      incoming: insertedIncoming,
      incomingCount: insertedIncomingCount,
      incomingRevealed: insertedIncoming && (wasNearBottom || insertedMine),
    };
  }

  function selectedConversationUnreadMarkers() {
    const selectedUserId = positiveInteger(app.dataset.selectedUserId);
    if (!selectedUserId) {
      return [];
    }
    return Array.from(
      app.querySelectorAll(
        `[data-chat-contact][data-user-id="${selectedUserId}"] [data-chat-contact-unread]`,
      ),
    );
  }

  function incrementSelectedConversationUnread(amount) {
    const increment = positiveInteger(amount);
    if (!increment) {
      return;
    }
    selectedConversationUnreadMarkers().forEach(function (marker) {
      const storedCount = boundedCount(Number(marker.dataset.unreadCount || "0"));
      const nextCount = boundedCount(storedCount + increment);
      marker.dataset.unreadCount = String(nextCount);
      marker.textContent = nextCount > 99 ? "99+" : String(nextCount);
      marker.hidden = false;
      marker.setAttribute("aria-label", `${nextCount} הודעות שלא נקראו`);
    });
  }

  function clearSelectedConversationUnread() {
    selectedConversationUnreadMarkers().forEach(function (marker) {
      marker.dataset.unreadCount = "0";
      marker.textContent = "0";
      marker.hidden = true;
      marker.setAttribute("aria-label", "אין הודעות שלא נקראו");
    });
  }

  function boundedCount(value) {
    return Number.isSafeInteger(value) && value > 0 ? Math.min(value, 9999) : 0;
  }

  function updateReadReceipts(throughMessageId) {
    const throughId = positiveInteger(throughMessageId);
    if (!throughId) {
      return;
    }
    messageLog.querySelectorAll(".chat-message-mine[data-message-id]").forEach(function (message) {
      const messageId = positiveInteger(message.dataset.messageId);
      const readMarker = message.querySelector("[data-chat-message-read]");
      if (readMarker && messageId && messageId <= throughId) {
        readMarker.hidden = false;
      }
    });
  }

  async function responsePayload(response) {
    const contentType = response.headers.get("Content-Type") || "";
    if (!contentType.includes("application/json")) {
      return {};
    }
    try {
      return await response.json();
    } catch (error) {
      return {};
    }
  }

  function errorMessage(payload, fallback) {
    if (payload && typeof payload.message === "string" && payload.message) {
      return payload.message;
    }
    if (payload && typeof payload.error === "string" && payload.error) {
      return payload.error;
    }
    return fallback;
  }

  function pollDelayAfterFailure(response) {
    if (response && response.status === 429) {
      const retryAfter = Number(response.headers.get("Retry-After"));
      if (Number.isFinite(retryAfter) && retryAfter > 0) {
        return Math.min(60000, Math.max(normalPollDelay, retryAfter * 1000));
      }
    }
    return Math.min(30000, normalPollDelay * (2 ** Math.min(consecutivePollFailures, 4)));
  }

  function schedulePoll(delay) {
    window.clearTimeout(pollTimer);
    if (pollingStopped || document.visibilityState !== "visible") {
      return;
    }
    pollTimer = window.setTimeout(pollMessages, Math.max(0, delay));
  }

  async function markConversationRead() {
    if (!app.dataset.markReadUrl || !latestMessageId || document.visibilityState !== "visible") {
      return;
    }
    if (markingRead) {
      markReadQueued = true;
      return;
    }
    markingRead = true;
    try {
      const data = new FormData();
      data.append("through_id", String(latestMessageId));
      const response = await fetch(app.dataset.markReadUrl, {
        method: "POST",
        credentials: "same-origin",
        cache: "no-store",
        headers: {
          Accept: "application/json",
          "X-CSRFToken": csrfInput ? csrfInput.value : "",
        },
        body: data,
      });
      if (response.ok) {
        clearSelectedConversationUnread();
        window.dispatchEvent(new CustomEvent("stockvision:chat-read"));
      }
    } catch (error) {
      // The next successful message poll will retry the read acknowledgement.
    } finally {
      markingRead = false;
      if (markReadQueued) {
        markReadQueued = false;
        markConversationRead();
      }
    }
  }

  async function pollMessages() {
    if (pollInFlight || document.visibilityState !== "visible" || !navigator.onLine) {
      schedulePoll(normalPollDelay);
      return;
    }
    pollInFlight = true;
    const url = new URL(app.dataset.feedUrl, window.location.origin);
    if (latestMessageId) {
      url.searchParams.set("after_id", String(latestMessageId));
    }
    url.searchParams.set("limit", "50");
    const controller = new AbortController();
    const timeout = window.setTimeout(function () {
      controller.abort();
    }, 10000);
    let response = null;
    try {
      response = await fetch(url.href, {
        method: "GET",
        credentials: "same-origin",
        cache: "no-store",
        headers: {Accept: "application/json"},
        signal: controller.signal,
      });
      if (response.redirected || response.status === 401) {
        pollingStopped = true;
        setStatus("פג תוקף ההתחברות. יש לרענן את העמוד ולהתחבר מחדש.", "error");
        window.clearTimeout(pollTimer);
        return;
      }
      const payload = await responsePayload(response);
      if (!response.ok) {
        throw new Error(errorMessage(payload, "לא ניתן לעדכן את השיחה כרגע."));
      }
      const result = insertMessages(extractMessages(payload), "append");
      updateReadReceipts(payload.read_through_message_id);
      if (positiveInteger(payload.latest_message_id)) {
        latestMessageId = Math.max(latestMessageId, positiveInteger(payload.latest_message_id));
      }
      consecutivePollFailures = 0;
      if (status && status.dataset.state === "poll-error") {
        setStatus("", "");
      }
      if (result.incomingRevealed) {
        await markConversationRead();
      } else if (result.incoming) {
        incrementSelectedConversationUnread(result.incomingCount);
      }
    } catch (error) {
      consecutivePollFailures += 1;
      setStatus("העדכון החי הופסק זמנית; המערכת תנסה שוב אוטומטית.", "poll-error");
    } finally {
      window.clearTimeout(timeout);
      pollInFlight = false;
      schedulePoll(consecutivePollFailures ? pollDelayAfterFailure(response) : normalPollDelay);
    }
  }

  async function loadOlderMessages() {
    if (!loadOlderButton || loadingOlder || !oldestMessageId) {
      return;
    }
    loadingOlder = true;
    loadOlderButton.disabled = true;
    const url = new URL(app.dataset.feedUrl, window.location.origin);
    url.searchParams.set("before_id", String(oldestMessageId));
    url.searchParams.set("limit", "50");
    try {
      const response = await fetch(url.href, {
        method: "GET",
        credentials: "same-origin",
        cache: "no-store",
        headers: {Accept: "application/json"},
      });
      const payload = await responsePayload(response);
      if (!response.ok) {
        throw new Error(errorMessage(payload, "לא ניתן לטעון הודעות קודמות."));
      }
      insertMessages(extractMessages(payload), "prepend");
      updateReadReceipts(payload.read_through_message_id);
      if (positiveInteger(payload.oldest_message_id)) {
        oldestMessageId = Math.min(oldestMessageId, positiveInteger(payload.oldest_message_id));
      }
      loadOlderButton.hidden = payload.has_older === false || extractMessages(payload).length === 0;
    } catch (error) {
      setStatus(error instanceof Error ? error.message : "לא ניתן לטעון הודעות קודמות.", "error");
    } finally {
      loadingOlder = false;
      loadOlderButton.disabled = false;
    }
  }

  async function submitMessage(event) {
    event.preventDefault();
    if (!bodyInput || !sendButton || !clientTokenInput) {
      return;
    }
    if (!bodyInput.value.trim()) {
      setStatus("יש לכתוב תוכן להודעה.", "error");
      bodyInput.focus();
      return;
    }
    if (selectedFile(imageInput) && selectedFile(videoInput)) {
      setStatus("ניתן לצרף תמונה או וידאו, אך לא את שניהם.", "error");
      return;
    }
    if (selectedFile(imageInput) && !validateSelectedAttachment(imageInput, videoInput, "image")) {
      return;
    }
    if (selectedFile(videoInput) && !validateSelectedAttachment(videoInput, imageInput, "video")) {
      return;
    }

    ensureClientToken();
    sendButton.disabled = true;
    setStatus("שולח את ההודעה...", "");
    try {
      const response = await fetch(app.dataset.sendUrl, {
        method: "POST",
        credentials: "same-origin",
        cache: "no-store",
        headers: {
          Accept: "application/json",
          "X-CSRFToken": csrfInput ? csrfInput.value : "",
        },
        body: new FormData(form),
      });
      if (response.redirected || response.status === 401) {
        throw new Error("פג תוקף ההתחברות. יש לרענן את העמוד ולהתחבר מחדש.");
      }
      const payload = await responsePayload(response);
      if (!response.ok) {
        throw new Error(errorMessage(payload, "שליחת ההודעה נכשלה."));
      }
      const result = insertMessages(extractMessages(payload), "append");
      updateReadReceipts(payload.read_through_message_id);
      if (positiveInteger(payload.latest_message_id)) {
        latestMessageId = Math.max(latestMessageId, positiveInteger(payload.latest_message_id));
      }
      clientTokenInput.value = newClientToken();
      bodyInput.value = "";
      clearAttachments();
      updateCharacterCount();
      setStatus(result.count ? "ההודעה נשלחה." : "ההודעה כבר התקבלה ונשמרה.", "success");
      bodyInput.focus();
      schedulePoll(0);
    } catch (error) {
      setStatus(error instanceof Error ? error.message : "שליחת ההודעה נכשלה.", "error");
    } finally {
      sendButton.disabled = false;
    }
  }

  function submitOnDesktopEnter(event) {
    if (
      event.key !== "Enter"
      || event.shiftKey
      || event.isComposing
      || event.keyCode === 229
    ) {
      return;
    }
    if (
      typeof window.matchMedia === "function"
      && !window.matchMedia("(hover: hover) and (pointer: fine)").matches
    ) {
      return;
    }

    event.preventDefault();
    if (sendButton.disabled) {
      return;
    }
    if (typeof form.requestSubmit === "function") {
      form.requestSubmit(sendButton);
    } else {
      sendButton.click();
    }
  }

  if (bodyInput) {
    bodyInput.addEventListener("input", updateCharacterCount);
    bodyInput.addEventListener("keydown", submitOnDesktopEnter);
  }
  if (imageInput) {
    imageInput.addEventListener("change", function () {
      validateSelectedAttachment(imageInput, videoInput, "image");
    });
  }
  if (videoInput) {
    videoInput.addEventListener("change", function () {
      validateSelectedAttachment(videoInput, imageInput, "video");
    });
  }
  if (removeAttachmentButton) {
    removeAttachmentButton.addEventListener("click", function () {
      clearAttachments();
      setStatus("הקובץ הוסר מההודעה.", "");
    });
  }
  if (loadOlderButton) {
    loadOlderButton.addEventListener("click", loadOlderMessages);
  }
  if (newMessagesButton) {
    newMessagesButton.addEventListener("click", function () {
      scrollToBottom("smooth");
      markConversationRead();
    });
  }
  form.addEventListener("submit", submitMessage);
  document.addEventListener("visibilitychange", function () {
    if (document.visibilityState === "visible") {
      schedulePoll(0);
      if (isNearBottom()) {
        markConversationRead();
      }
    } else {
      window.clearTimeout(pollTimer);
    }
  });
  window.addEventListener("online", function () {
    schedulePoll(0);
  });
  window.addEventListener("focus", function () {
    schedulePoll(0);
  });
  window.addEventListener("pagehide", function () {
    window.clearTimeout(pollTimer);
    window.clearTimeout(contactSearchTimer);
    if (contactSearchController) {
      contactSearchController.abort();
    }
  });

  ensureClientToken();
  updateCharacterCount();
  scrollToBottom("auto");
  markConversationRead();
  schedulePoll(normalPollDelay);
})();
