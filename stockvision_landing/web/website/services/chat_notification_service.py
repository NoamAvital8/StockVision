"""Create privacy-preserving Web Push events for private chat messages."""

from __future__ import annotations

from ..chat_models import ChatMessage
from ..models import NotificationEvent, User
from . import notification_service


CHAT_MESSAGE_KIND = notification_service.CHAT_MESSAGE_EVENT


def record_message_notification(
    message: ChatMessage,
    sender: User,
    recipient: User,
) -> NotificationEvent | None:
    """Queue a generic Web Push event for a flushed direct message.

    Polling supplies the in-app unread state for every recipient.  A durable
    Push event is added only when the recipient has an active subscription;
    chat intentionally does not fall back to email.  The notification never
    includes the private message body, so lock screens and unrelated pages do
    not disclose message content.
    """
    if message.id is None or message.created_at is None:
        raise ValueError("The chat message must be flushed before notification.")
    if sender.id == recipient.id:
        return None
    if not notification_service.user_has_active_push_subscription(recipient.id):
        return None

    return notification_service.queue_notification_event(
        user_id=recipient.id,
        event_type=CHAT_MESSAGE_KIND,
        idempotency_key=f"chat:message:{message.id}:recipient:{recipient.id}",
        title="הודעה פרטית חדשה",
        body=f"{sender.username} שלח/ה לך הודעה פרטית.",
        target_url=f"/chat/with/{sender.id}#message-{message.id}",
        channels=(notification_service.WEB_PUSH_CHANNEL,),
        source_type="chat_message",
        source_id=str(message.id),
        payload={
            "sender_user_id": sender.id,
            "message_id": message.id,
            "message_created_at": message.created_at.isoformat(),
        },
        fallback_email_when_push_unavailable=False,
        commit=False,
    )
