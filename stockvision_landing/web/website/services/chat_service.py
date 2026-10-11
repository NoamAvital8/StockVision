"""Private-chat validation, persistence, history, and durable abuse controls."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from math import ceil

from flask import current_app
from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from .. import db
from ..chat_models import ChatConversation, ChatMessage, ChatMessageCreation
from ..models import User, utc_now
from . import chat_notification_service


MAX_MESSAGE_BODY_LENGTH = 2_000
MAX_MESSAGES_PER_24_HOURS = 200
MESSAGE_QUOTA_WINDOW = timedelta(hours=24)
MAX_INITIAL_MESSAGES = 50
MAX_INCREMENTAL_MESSAGES = 100
MAX_CONVERSATION_SUMMARIES = 100
MAX_INITIAL_CONTACTS = 50
MAX_CONTACT_SEARCH_RESULTS = 20
MAX_CONTACT_SEARCH_LENGTH = 30
MAX_DATABASE_INTEGER = 2_147_483_647
SELF_MESSAGE_LIFETIME = timedelta(days=7)


class ChatDomainError(ValueError):
    """Represent a defined private-chat failure and its HTTP response."""

    code = "chat_error"

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 400,
        retry_after_seconds: int | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retry_after_seconds = retry_after_seconds


class ChatNotFoundError(ChatDomainError):
    code = "chat_not_found"

    def __init__(self, message: str = "המשתמש או השיחה לא נמצאו.") -> None:
        super().__init__(message, status_code=404)


class ChatConflictError(ChatDomainError):
    code = "chat_conflict"

    def __init__(self, message: str) -> None:
        super().__init__(message, status_code=409)


class ChatQuotaError(ChatDomainError):
    code = "chat_quota_exceeded"

    def __init__(self, retry_after_seconds: int) -> None:
        super().__init__(
            "הגעת למגבלת 200 הודעות ב-24 שעות. נסו שוב מאוחר יותר.",
            status_code=429,
            retry_after_seconds=max(1, retry_after_seconds),
        )


class ChatPersistenceError(RuntimeError):
    """Represent an unavailable database transaction."""


def normalize_message_body(value: object) -> str:
    """Return required trimmed text within the documented 2,000-char limit."""
    if not isinstance(value, str):
        raise ChatDomainError("תוכן ההודעה חייב להיות טקסט.")
    body = value.strip()
    if not body:
        raise ChatDomainError("יש לכתוב תוכן להודעה.")
    if len(body) > MAX_MESSAGE_BODY_LENGTH:
        raise ChatDomainError(
            f"הודעה יכולה להכיל עד {MAX_MESSAGE_BODY_LENGTH:,} תווים.",
            status_code=413,
        )
    return body


def normalize_client_token(value: object) -> str:
    """Validate and canonicalize the client UUID used for idempotent retries."""
    if not isinstance(value, str):
        raise ChatDomainError("מזהה שליחת ההודעה אינו תקין.")
    try:
        token = str(uuid.UUID(value.strip()))
    except (ValueError, AttributeError):
        raise ChatDomainError("מזהה שליחת ההודעה אינו תקין.") from None
    return token


def verified_recipient(recipient_id: object, sender_id: int) -> User:
    """Return one verified recipient, including the sender for self-chat."""
    if isinstance(recipient_id, bool):
        raise ChatNotFoundError()
    if isinstance(recipient_id, int):
        normalized_id = recipient_id
    elif isinstance(recipient_id, str):
        normalized = recipient_id.strip()
        if (
            not normalized.isascii()
            or not normalized.isdecimal()
            or len(normalized) > 10
        ):
            raise ChatNotFoundError()
        normalized_id = int(normalized)
    else:
        raise ChatNotFoundError()
    if normalized_id <= 0 or normalized_id > MAX_DATABASE_INTEGER:
        raise ChatNotFoundError()
    recipient = User.query.filter_by(id=normalized_id).first()
    if recipient is None or recipient.email_verified_at is None:
        raise ChatNotFoundError()
    return recipient


def initial_contacts(user_id: int) -> list[User]:
    """Return a bounded alphabetical starter list of verified recipients."""
    return (
        User.query.filter(User.email_verified_at.is_not(None))
        .order_by((User.id != user_id).asc(), func.lower(User.username).asc(), User.id.asc())
        .limit(MAX_INITIAL_CONTACTS)
        .all()
    )


def search_contacts(user_id: int, query: object) -> list[User]:
    """Search verified usernames with escaped SQL wildcards and a hard cap."""
    if not isinstance(query, str):
        raise ChatDomainError("החיפוש חייב להיות טקסט.")
    normalized = query.strip()
    if len(normalized) > MAX_CONTACT_SEARCH_LENGTH:
        raise ChatDomainError(
            f"החיפוש יכול להכיל עד {MAX_CONTACT_SEARCH_LENGTH} תווים."
        )
    filters = [User.email_verified_at.is_not(None)]
    if normalized:
        escaped = (
            normalized.replace("\\", "\\\\")
            .replace("%", "\\%")
            .replace("_", "\\_")
        )
        filters.append(User.username.ilike(f"%{escaped}%", escape="\\"))
    return (
        User.query.filter(*filters)
        .order_by((User.id != user_id).asc(), func.lower(User.username).asc(), User.id.asc())
        .limit(MAX_CONTACT_SEARCH_RESULTS)
        .all()
    )


def participant_pair(first_user_id: int, second_user_id: int) -> tuple[int, int]:
    """Return the canonical ordered pair used by conversation uniqueness."""
    return tuple(sorted((first_user_id, second_user_id)))


def verified_recipient_by_username(username: object, sender_id: int) -> User:
    """Resolve an exact verified username for the bearer-token API."""
    if not isinstance(username, str):
        raise ChatNotFoundError()
    normalized = username.strip()
    if not normalized or len(normalized) > 30:
        raise ChatNotFoundError()
    recipient = User.query.filter(func.lower(User.username) == normalized.casefold()).first()
    if recipient is None or recipient.email_verified_at is None:
        raise ChatNotFoundError()
    return recipient


def find_conversation(
    first_user_id: int,
    second_user_id: int,
    *,
    lock: bool = False,
) -> ChatConversation | None:
    """Find the unique conversation for an ordered participant pair."""
    participant_one_id, participant_two_id = participant_pair(
        first_user_id,
        second_user_id,
    )
    query = ChatConversation.query.filter_by(
        participant_one_id=participant_one_id,
        participant_two_id=participant_two_id,
    )
    if lock:
        query = query.with_for_update()
    return query.first()


def _locked_verified_users(sender_id: int, recipient_id: int) -> tuple[User, User]:
    """Lock both participant rows in stable order and recheck account state."""
    locked = (
        User.query.filter(User.id.in_(sorted((sender_id, recipient_id))))
        .order_by(User.id.asc())
        .with_for_update()
        .all()
    )
    by_id = {user.id: user for user in locked}
    sender = by_id.get(sender_id)
    recipient = by_id.get(recipient_id)
    if sender is None or sender.email_verified_at is None:
        raise ChatNotFoundError("חשבון השולח לא נמצא.")
    if recipient is None or recipient.email_verified_at is None:
        raise ChatNotFoundError()
    return sender, recipient


def _existing_idempotent_message(
    sender_id: int,
    client_token: str,
) -> ChatMessage | None:
    return ChatMessage.query.filter_by(
        sender_id=sender_id,
        client_token=client_token,
    ).first()


def existing_idempotent_message(
    sender_id: int,
    recipient_id: int,
    body: object,
    client_token: object,
) -> ChatMessage | None:
    """Return an exact prior retry or reject reuse for different content."""
    normalized_body = normalize_message_body(body)
    token = normalize_client_token(client_token)
    existing = _existing_idempotent_message(sender_id, token)
    if existing is None:
        return None
    _assert_idempotent_match(existing, recipient_id, normalized_body)
    return existing


def _assert_idempotent_match(
    existing: ChatMessage,
    recipient_id: int,
    body: str,
) -> None:
    if existing.recipient_id != recipient_id or existing.body != body:
        raise ChatConflictError(
            "מזהה השליחה כבר שימש להודעה אחרת. רעננו ונסו שוב."
        )


def _enforce_daily_quota(sender_id: int, moment: datetime) -> None:
    cutoff = moment - MESSAGE_QUOTA_WINDOW
    # Retain the active window even after a conversation is deleted, while
    # removing expired rows so this defensive ledger remains bounded.
    ChatMessageCreation.query.filter(
        ChatMessageCreation.user_id == sender_id,
        ChatMessageCreation.created_at < cutoff,
    ).delete(synchronize_session=False)
    successful = (
        ChatMessageCreation.query.filter(
            ChatMessageCreation.user_id == sender_id,
            ChatMessageCreation.created_at >= cutoff,
        )
        .order_by(ChatMessageCreation.created_at.asc())
        .all()
    )
    if len(successful) < MAX_MESSAGES_PER_24_HOURS:
        return
    retry_at = successful[0].created_at + MESSAGE_QUOTA_WINDOW
    retry_after = max(1, ceil((retry_at - moment).total_seconds()))
    raise ChatQuotaError(retry_after)


def precheck_daily_quota(
    sender_id: int,
    moment: datetime | None = None,
) -> None:
    """Reject an exhausted sender before expensive attachment inspection.

    This intentionally remains a read-only early check.  The authoritative
    check still runs after participant row locks in :func:`send_message`, so a
    concurrent boundary race can never persist message 201.
    """
    checked_at = moment or utc_now()
    if not isinstance(checked_at, datetime):
        raise ChatDomainError("זמן בדיקת מגבלת ההודעות אינו תקין.")
    if checked_at.tzinfo is not None:
        checked_at = checked_at.astimezone(timezone.utc).replace(tzinfo=None)
    cutoff = checked_at - MESSAGE_QUOTA_WINDOW
    successful = (
        ChatMessageCreation.query.filter(
            ChatMessageCreation.user_id == sender_id,
            ChatMessageCreation.created_at >= cutoff,
        )
        .order_by(ChatMessageCreation.created_at.asc())
        .limit(MAX_MESSAGES_PER_24_HOURS)
        .all()
    )
    if len(successful) < MAX_MESSAGES_PER_24_HOURS:
        return
    retry_at = successful[0].created_at + MESSAGE_QUOTA_WINDOW
    raise ChatQuotaError(max(1, ceil((retry_at - checked_at).total_seconds())))


def send_message(
    *,
    sender_id: int,
    recipient_id: int,
    body: object,
    client_token: object,
    image_filename: str | None = None,
    video_filename: str | None = None,
    created_at: datetime | None = None,
) -> tuple[ChatMessage, bool]:
    """Atomically persist a private message, quota row, and optional Push."""
    if (
        isinstance(sender_id, bool)
        or not isinstance(sender_id, int)
        or sender_id <= 0
        or sender_id > MAX_DATABASE_INTEGER
        or isinstance(recipient_id, bool)
        or not isinstance(recipient_id, int)
        or recipient_id <= 0
        or recipient_id > MAX_DATABASE_INTEGER
    ):
        raise ChatNotFoundError()
    normalized_body = normalize_message_body(body)
    token = normalize_client_token(client_token)
    if image_filename is not None and video_filename is not None:
        raise ChatDomainError("ניתן לצרף תמונה או וידאו, אך לא את שניהם.")
    if image_filename is not None and not isinstance(image_filename, str):
        raise ChatDomainError("קובץ התמונה אינו תקין.")
    if video_filename is not None and not isinstance(video_filename, str):
        raise ChatDomainError("קובץ הווידאו אינו תקין.")
    moment = created_at or utc_now()
    if not isinstance(moment, datetime):
        raise ChatDomainError("זמן ההודעה אינו תקין.")
    if moment.tzinfo is not None:
        moment = moment.astimezone(timezone.utc).replace(tzinfo=None)

    try:
        sender, recipient = _locked_verified_users(sender_id, recipient_id)
        existing = _existing_idempotent_message(sender_id, token)
        if existing is not None:
            _assert_idempotent_match(existing, recipient_id, normalized_body)
            db.session.rollback()
            return existing, False

        conversation = find_conversation(sender_id, recipient_id, lock=True)
        if conversation is None:
            participant_one_id, participant_two_id = participant_pair(
                sender_id,
                recipient_id,
            )
            conversation = ChatConversation(
                participant_one_id=participant_one_id,
                participant_two_id=participant_two_id,
                created_at=moment,
                last_message_at=moment,
            )
            db.session.add(conversation)
            db.session.flush()

        _enforce_daily_quota(sender_id, moment)
        message = ChatMessage(
            conversation_id=conversation.id,
            sender_id=sender_id,
            recipient_id=recipient_id,
            client_token=token,
            body=normalized_body,
            image_filename=image_filename,
            video_filename=video_filename,
            created_at=moment,
            expires_at=(
                moment + SELF_MESSAGE_LIFETIME
                if sender_id == recipient_id and conversation.temporary_mode
                else None
            ),
            read_at=moment if sender_id == recipient_id else None,
        )
        db.session.add(message)
        db.session.flush()
        db.session.add(
            ChatMessageCreation(
                user_id=sender_id,
                message_id=message.id,
                created_at=moment,
            )
        )
        if conversation.last_message_at is None or moment > conversation.last_message_at:
            conversation.last_message_at = moment
        chat_notification_service.record_message_notification(
            message,
            sender,
            recipient,
        )
        db.session.commit()
        return message, True
    except ChatDomainError:
        db.session.rollback()
        raise
    except IntegrityError as exc:
        db.session.rollback()
        existing = _existing_idempotent_message(sender_id, token)
        if existing is not None:
            _assert_idempotent_match(existing, recipient_id, normalized_body)
            return existing, False
        current_app.logger.error(
            "Private chat persistence conflicted (%s).",
            type(exc).__name__,
        )
        raise ChatPersistenceError("The chat message could not be saved.") from exc
    except (SQLAlchemyError, ValueError) as exc:
        db.session.rollback()
        current_app.logger.error(
            "Private chat persistence failed (%s).",
            type(exc).__name__,
        )
        raise ChatPersistenceError("The chat message could not be saved.") from exc


def conversation_messages(
    conversation: ChatConversation | None,
    *,
    before_id: int | None = None,
    after_id: int | None = None,
    limit: int | None = None,
) -> tuple[list[ChatMessage], bool]:
    """Return one bounded ordered history page and whether older rows remain."""
    if before_id is not None and after_id is not None:
        raise ChatDomainError("ניתן לבקש הודעות ישנות או חדשות, לא את שתיהן.")
    if conversation is None:
        return [], False
    maximum = (
        MAX_INCREMENTAL_MESSAGES
        if after_id is not None
        else MAX_INITIAL_MESSAGES
    )
    page_size = maximum if limit is None else min(maximum, limit)
    if isinstance(page_size, bool) or not isinstance(page_size, int) or page_size <= 0:
        raise ChatDomainError("מגבלת מספר ההודעות אינה תקינה.")
    moment = utc_now()
    query = ChatMessage.query.filter_by(conversation_id=conversation.id).filter(
        or_(ChatMessage.expires_at.is_(None), ChatMessage.expires_at > moment)
    )
    if before_id is not None:
        query = query.filter(ChatMessage.id < before_id)
        messages = (
            query.order_by(ChatMessage.id.desc())
            .limit(page_size)
            .all()
        )
        messages.reverse()
    elif after_id is not None:
        messages = (
            query.filter(ChatMessage.id > after_id)
            .order_by(ChatMessage.id.asc())
            .limit(page_size)
            .all()
        )
    else:
        messages = (
            query.order_by(ChatMessage.id.desc())
            .limit(page_size)
            .all()
        )
        messages.reverse()
    first_id = messages[0].id if messages else None
    has_older = bool(
        first_id
        and ChatMessage.query.filter(
            ChatMessage.conversation_id == conversation.id,
            ChatMessage.id < first_id,
            or_(ChatMessage.expires_at.is_(None), ChatMessage.expires_at > moment),
        ).first()
    )
    return messages, has_older


def conversation_summaries(user_id: int) -> list[dict[str, object]]:
    """Return bounded recent conversation previews without loading histories."""
    conversations = (
        ChatConversation.query.filter(
            or_(
                ChatConversation.participant_one_id == user_id,
                ChatConversation.participant_two_id == user_id,
            )
        )
        .order_by(
            ChatConversation.last_message_at.desc(),
            ChatConversation.id.desc(),
        )
        .limit(MAX_CONVERSATION_SUMMARIES)
        .all()
    )
    conversation_ids = [conversation.id for conversation in conversations]
    last_messages: dict[int, ChatMessage] = {}
    unread_counts: dict[int, int] = {}
    if conversation_ids:
        moment = utc_now()
        last_message_rows = (
            db.session.query(
                ChatMessage.conversation_id,
                func.max(ChatMessage.id).label("message_id"),
            )
            .filter(ChatMessage.conversation_id.in_(conversation_ids))
            .filter(or_(ChatMessage.expires_at.is_(None), ChatMessage.expires_at > moment))
            .group_by(ChatMessage.conversation_id)
            .all()
        )
        last_message_ids = [row.message_id for row in last_message_rows]
        last_messages = {
            message.conversation_id: message
            for message in ChatMessage.query.filter(
                ChatMessage.id.in_(last_message_ids)
            ).all()
        }
        unread_counts = {
            conversation_id: int(count)
            for conversation_id, count in (
                db.session.query(
                    ChatMessage.conversation_id,
                    func.count(ChatMessage.id),
                )
                .filter(
                    ChatMessage.conversation_id.in_(conversation_ids),
                    ChatMessage.recipient_id == user_id,
                    ChatMessage.read_at.is_(None),
                    or_(ChatMessage.expires_at.is_(None), ChatMessage.expires_at > moment),
                )
                .group_by(ChatMessage.conversation_id)
                .all()
            )
        }
    summaries: list[dict[str, object]] = []
    for conversation in conversations:
        other = conversation.other_participant(user_id)
        if other is None:
            continue
        last_message = last_messages.get(conversation.id)
        conversation_unread_count = unread_counts.get(conversation.id, 0)
        summaries.append(
            {
                "user": other,
                "last_message": last_message,
                "last_message_preview": (
                    last_message.body[:80] if last_message is not None else ""
                ),
                "unread_count": conversation_unread_count,
            }
        )
    return summaries


def unread_count(user_id: int) -> int:
    """Count all unread private messages for one recipient."""
    moment = utc_now()
    return ChatMessage.query.filter_by(recipient_id=user_id, read_at=None).filter(
        or_(ChatMessage.expires_at.is_(None), ChatMessage.expires_at > moment)
    ).count()


def sent_read_through_id(
    conversation: ChatConversation | None,
    sender_id: int,
) -> int:
    """Return the newest sent message the other participant has acknowledged."""
    if conversation is None:
        return 0
    value = (
        db.session.query(func.max(ChatMessage.id))
        .filter(
            ChatMessage.conversation_id == conversation.id,
            ChatMessage.sender_id == sender_id,
            ChatMessage.read_at.is_not(None),
        )
        .scalar()
    )
    return int(value or 0)


def unread_summary(user_id: int) -> dict[str, object]:
    """Return generic unread metadata without exposing message bodies."""
    count = unread_count(user_id)
    moment = utc_now()
    newest = (
        ChatMessage.query.filter_by(recipient_id=user_id, read_at=None)
        .filter(or_(ChatMessage.expires_at.is_(None), ChatMessage.expires_at > moment))
        .order_by(ChatMessage.id.desc())
        .first()
    )
    return {
        "unread_count": count,
        "newest_message_id": newest.id if newest is not None else None,
        "sender_id": newest.sender_id if newest is not None else None,
        "sender_username": newest.sender.username if newest is not None else None,
    }


def mark_conversation_read(
    conversation: ChatConversation | None,
    recipient_id: int,
    *,
    through_id: int | None = None,
) -> int:
    """Mark received rows read in a CSRF-protected explicit transaction."""
    if conversation is None or through_id is None:
        return 0
    query = ChatMessage.query.filter_by(
        conversation_id=conversation.id,
        recipient_id=recipient_id,
        read_at=None,
    )
    query = query.filter(ChatMessage.id <= through_id)
    try:
        updated = query.update(
            {ChatMessage.read_at: utc_now()},
            synchronize_session=False,
        )
        db.session.commit()
    except SQLAlchemyError as exc:
        db.session.rollback()
        current_app.logger.exception("Could not mark private chat as read.")
        raise ChatPersistenceError("The chat state could not be saved.") from exc
    return updated


def set_self_conversation_temporary_mode(user_id: int, enabled: bool) -> ChatConversation:
    """Enable or disable seven-day expiry for future self-messages."""
    try:
        conversation = find_conversation(user_id, user_id, lock=True)
        if conversation is None:
            moment = utc_now()
            conversation = ChatConversation(
                participant_one_id=user_id,
                participant_two_id=user_id,
                created_at=moment,
                last_message_at=moment,
            )
            db.session.add(conversation)
        conversation.temporary_mode = bool(enabled)
        db.session.commit()
        return conversation
    except SQLAlchemyError as exc:
        db.session.rollback()
        raise ChatPersistenceError("The self-chat setting could not be saved.") from exc


def delete_self_message(user_id: int, message_id: int) -> tuple[str | None, str | None]:
    """Permanently remove one self-message body and any attachment reference."""
    try:
        message = ChatMessage.query.filter_by(
            id=message_id,
            sender_id=user_id,
            recipient_id=user_id,
        ).with_for_update(of=ChatMessage).first()
        if message is None:
            raise ChatNotFoundError("ההודעה לא נמצאה.")
        conversation = message.conversation
        filenames = (message.image_filename, message.video_filename)
        db.session.delete(message)
        db.session.flush()
        newest = ChatMessage.query.filter_by(conversation_id=conversation.id).order_by(
            ChatMessage.created_at.desc(), ChatMessage.id.desc()
        ).first()
        if newest is None:
            conversation.last_message_at = conversation.created_at
        else:
            conversation.last_message_at = newest.created_at
        db.session.commit()
        return filenames
    except ChatDomainError:
        db.session.rollback()
        raise
    except SQLAlchemyError as exc:
        db.session.rollback()
        raise ChatPersistenceError("The self-message could not be deleted.") from exc


def clear_self_conversation(user_id: int) -> list[tuple[str | None, str | None]]:
    """Permanently remove all self-message content while retaining quota rows."""
    try:
        conversation = find_conversation(user_id, user_id, lock=True)
        if conversation is None:
            return []
        messages = ChatMessage.query.filter_by(conversation_id=conversation.id).all()
        filenames = [(row.image_filename, row.video_filename) for row in messages]
        for message in messages:
            db.session.delete(message)
        conversation.last_message_at = conversation.created_at
        db.session.commit()
        return filenames
    except SQLAlchemyError as exc:
        db.session.rollback()
        raise ChatPersistenceError("The self-conversation could not be cleared.") from exc


def purge_expired_self_messages(moment: datetime | None = None) -> list[tuple[str | None, str | None]]:
    """Physically delete expired temporary messages and return media references."""
    cutoff = moment or utc_now()
    try:
        messages = ChatMessage.query.filter(
            ChatMessage.expires_at.is_not(None),
            ChatMessage.expires_at <= cutoff,
            ChatMessage.sender_id == ChatMessage.recipient_id,
        ).all()
        filenames = [(row.image_filename, row.video_filename) for row in messages]
        conversation_ids = {row.conversation_id for row in messages}
        for message in messages:
            db.session.delete(message)
        db.session.flush()
        for conversation_id in conversation_ids:
            conversation = db.session.get(ChatConversation, conversation_id)
            if conversation is None:
                continue
            newest = ChatMessage.query.filter_by(conversation_id=conversation_id).order_by(
                ChatMessage.created_at.desc(), ChatMessage.id.desc()
            ).first()
            conversation.last_message_at = (
                newest.created_at if newest is not None else conversation.created_at
            )
        db.session.commit()
        return filenames
    except SQLAlchemyError as exc:
        db.session.rollback()
        raise ChatPersistenceError("Expired self-messages could not be deleted.") from exc
