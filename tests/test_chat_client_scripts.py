"""Static safety and bounded-live-update contracts for the chat client."""

from __future__ import annotations

from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
STATIC_ROOT = (
    PROJECT_ROOT / "stockvision_landing" / "web" / "website" / "static" / "js"
)


def _script(name: str) -> str:
    return (STATIC_ROOT / name).read_text(encoding="utf-8")


def test_active_chat_script_renders_untrusted_data_with_safe_dom_apis() -> None:
    """Message bodies and remote usernames never enter an HTML parser sink."""
    script = _script("chat.js")

    assert ".innerHTML" not in script
    assert ".outerHTML" not in script
    assert "body.textContent" in script
    assert "name.textContent" in script
    assert "safeConversationUrl" in script
    assert "safeMediaUrl" in script


def test_active_chat_polling_is_bounded_visible_and_non_overlapping() -> None:
    """The no-refresh loop pauses off-screen and backs off after failures."""
    script = _script("chat.js")

    assert "normalPollDelay = 2000" in script
    assert "pollInFlight" in script
    assert 'document.visibilityState !== "visible"' in script
    assert "AbortController" in script
    assert "Math.min(30000" in script
    assert 'url.searchParams.set("after_id"' in script
    assert 'url.searchParams.set("limit", "50")' in script
    assert "incomingRevealed" in script
    assert "if (result.incomingRevealed)" in script
    assert "!latestMessageId" in script
    assert 'data.append("through_id", String(latestMessageId))' in script


def test_chat_retry_and_contact_search_are_idempotent_and_bounded() -> None:
    """Network retries reuse a UUID and remote contact results stay capped."""
    script = _script("chat.js")

    assert "crypto.randomUUID" in script
    assert "clientTokenInput.value = newClientToken()" in script
    assert "window.setTimeout(function ()" in script
    assert "}, 250)" in script
    assert "payload.contacts.slice(0, 20)" in script
    assert "contactSearchController.abort()" in script


def test_desktop_enter_sends_and_shift_enter_keeps_a_newline() -> None:
    """Desktop Enter reuses form submission without breaking multiline or IME input."""
    script = _script("chat.js")
    template = (
        PROJECT_ROOT
        / "stockvision_landing"
        / "web"
        / "website"
        / "templates"
        / "chat"
        / "index.html"
    ).read_text(encoding="utf-8")

    assert 'bodyInput.addEventListener("keydown", submitOnDesktopEnter)' in script
    assert 'event.key !== "Enter"' in script
    assert "event.shiftKey" in script
    assert "event.isComposing" in script
    assert "event.keyCode === 229" in script
    assert 'window.matchMedia("(hover: hover) and (pointer: fine)")' in script
    assert "event.preventDefault()" in script
    assert "form.requestSubmit(sendButton)" in script
    assert "sendButton.click()" in script
    assert "Enter לשליחה · Shift+Enter לשורה חדשה" in template


def test_global_unread_toast_never_renders_private_message_content() -> None:
    """Unrelated pages show only a generic new-private-message notice."""
    script = _script("chat_notifications.js")

    assert ".innerHTML" not in script
    assert "latest.body" not in script
    assert "payload.preview" not in script
    assert 'toastBody.textContent = "התקבלה הודעה פרטית חדשה."' in script
    assert 'parsed.pathname === "/chat"' in script
    assert 'parsed.pathname.startsWith("/chat/")' in script
    assert "normalDelay = 15000" in script
    assert "newestUnreadMessageId" in script
    assert "newestMessageId > newestUnreadMessageId" in script
    assert "count > previousUnreadCount" in script
    assert "newestMessageId === 0 && count > previousUnreadCount" not in script
    assert (
        "newestMessageId > newestUnreadMessageId\n"
        "          || count > previousUnreadCount"
    ) in script


def test_web_push_can_be_enabled_in_any_supported_secure_browser() -> None:
    """Push setup must not be hidden merely because a browser is not standalone."""
    script = _script("notification_push.js")

    assert '"PushManager" in window' in script
    assert '"Notification" in window' in script
    assert "isStandalone" not in script
    assert "display-mode" not in script
    assert "installed web app" not in script


def test_sidebar_unread_markers_keep_a_numeric_count_beyond_99_plus() -> None:
    """A hidden zero marker can appear later without parsing presentation text."""
    script = _script("chat.js")
    template = (
        PROJECT_ROOT
        / "stockvision_landing"
        / "web"
        / "website"
        / "templates"
        / "chat"
        / "index.html"
    ).read_text(encoding="utf-8")

    assert "marker.dataset.unreadCount" in script
    assert 'marker.dataset.unreadCount = "0"' in script
    assert "Number(marker.textContent" not in script
    assert template.count("data-chat-contact-unread") >= 2
    assert 'data-unread-count="0"' in template
