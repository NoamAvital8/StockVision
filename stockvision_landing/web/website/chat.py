"""Participant-only private-chat pages and bounded incremental JSON APIs."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from flask import (
    Blueprint,
    Response,
    abort,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_from_directory,
    url_for,
)
from flask_login import current_user, login_required

from . import db, ip_rate_limit_key, limiter
from .chat_models import ChatMessage
from .services import chat_media_service, chat_service, time_service


chat = Blueprint("chat", __name__, url_prefix="/chat")


@chat.before_request
def purge_expired_self_messages() -> None:
    """Remove expired self-message content before serving chat resources."""
    try:
        filenames = chat_service.purge_expired_self_messages()
    except chat_service.ChatPersistenceError:
        current_app.logger.warning("Could not purge expired self-chat messages.")
        return
    for image_filename, video_filename in filenames:
        chat_media_service.remove_stored_chat_media(image_filename, video_filename)


@chat.after_request
def protect_private_chat_response(response: Response) -> Response:
    """Prevent private histories, metadata, and attachments from being cached."""
    response.headers["Cache-Control"] = "private, no-store, max-age=0"
    response.headers["Pragma"] = "no-cache"
    return response


def _prefers_json() -> bool:
    if request.is_json:
        return True
    accept = request.accept_mimetypes
    json_quality = accept.quality("application/json")
    html_quality = accept.quality("text/html")
    return json_quality > 0 and json_quality >= html_quality


def _serialize_message(message: ChatMessage) -> dict[str, object]:
    media_type = None
    if message.image_filename:
        media_type = "image"
    elif message.video_filename:
        media_type = "video"
    return {
        "id": message.id,
        "body": message.body,
        "sender_id": message.sender_id,
        "recipient_id": message.recipient_id,
        "sender_username": message.sender.username,
        "is_mine": message.sender_id == current_user.id,
        "created_at": message.created_at.isoformat(),
        "created_at_display": time_service.format_israel_datetime(
            message.created_at
        ),
        "read_at": message.read_at.isoformat() if message.read_at else None,
        "expires_at": message.expires_at.isoformat() if message.expires_at else None,
        "delete_url": (
            url_for("chat.delete_self_message", message_id=message.id)
            if message.sender_id == message.recipient_id == current_user.id
            else None
        ),
        "media_type": media_type,
        "media_url": (
            url_for("chat.media", message_id=message.id)
            if media_type is not None
            else None
        ),
    }


def _json_error(
    error: Exception,
    *,
    status_code: int,
    code: str,
    retry_after_seconds: int | None = None,
) -> tuple[Response, int] | tuple[Response, int, dict[str, str]]:
    response = jsonify({"error": code, "message": str(error)})
    if retry_after_seconds is not None:
        return response, status_code, {"Retry-After": str(retry_after_seconds)}
    return response, status_code


def _render_chat(
    selected_user: Any | None = None,
    *,
    status_code: int = 200,
) -> str | tuple[str, int]:
    conversation = None
    messages: list[ChatMessage] = []
    has_older = False
    if selected_user is not None:
        conversation = chat_service.find_conversation(
            current_user.id,
            selected_user.id,
        )
        messages, has_older = chat_service.conversation_messages(conversation)
    rendered = render_template(
        "chat/index.html",
        active_page="chat",
        contacts=chat_service.initial_contacts(current_user.id),
        conversation_summaries=chat_service.conversation_summaries(
            current_user.id
        ),
        selected_user=selected_user,
        messages=messages,
        has_older=has_older,
        oldest_message_id=messages[0].id if messages else 0,
        latest_message_id=messages[-1].id if messages else 0,
        max_message_body_length=chat_service.MAX_MESSAGE_BODY_LENGTH,
        chat_image_max_bytes=int(current_app.config["CHAT_IMAGE_MAX_BYTES"]),
        chat_video_max_bytes=int(current_app.config["CHAT_VIDEO_MAX_BYTES"]),
        client_token=str(uuid.uuid4()),
        is_self_chat=bool(
            selected_user is not None and selected_user.id == current_user.id
        ),
        temporary_mode=bool(conversation and conversation.temporary_mode),
    )
    if status_code == 200:
        return rendered
    return rendered, status_code


def _domain_error_response(
    error: chat_service.ChatDomainError,
    *,
    selected_user: Any | None = None,
) -> Any:
    if _prefers_json():
        return _json_error(
            error,
            status_code=error.status_code,
            code=error.code,
            retry_after_seconds=error.retry_after_seconds,
        )
    flash(str(error), "error")
    rendered = _render_chat(selected_user, status_code=error.status_code)
    if error.retry_after_seconds is None:
        return rendered
    if isinstance(rendered, tuple):
        body, status_code = rendered
    else:
        body, status_code = rendered, error.status_code
    response = current_app.make_response((body, status_code))
    response.headers["Retry-After"] = str(error.retry_after_seconds)
    return response


def _parse_optional_positive_integer(name: str) -> int | None:
    raw_value = request.args.get(name)
    if raw_value is None or raw_value == "":
        return None
    if (
        not raw_value.isascii()
        or not raw_value.isdecimal()
        or len(raw_value) > 10
    ):
        raise chat_service.ChatDomainError(f"הפרמטר {name} אינו תקין.")
    value = int(raw_value)
    if value <= 0 or value > chat_service.MAX_DATABASE_INTEGER:
        raise chat_service.ChatDomainError(f"הפרמטר {name} אינו תקין.")
    return value


def _chat_request_has_no_attachment() -> bool:
    """Let text-only sends bypass the tighter parser/scanner request budget."""
    return not (
        chat_media_service.file_was_supplied(request.files.get("image"))
        or chat_media_service.file_was_supplied(request.files.get("video"))
    )


@chat.get("")
@chat.get("/")
@login_required
@limiter.limit("60 per minute")
@limiter.limit("240 per minute", key_func=ip_rate_limit_key)
def index() -> str:
    """Show a bounded list of recent conversations and starter contacts."""
    return _render_chat()


@chat.get("/with/<int:user_id>")
@login_required
@limiter.limit("120 per minute")
@limiter.limit("300 per minute", key_func=ip_rate_limit_key)
def conversation(user_id: int) -> str:
    """Show the newest bounded page in one participant-only conversation."""
    try:
        selected_user = chat_service.verified_recipient(user_id, current_user.id)
    except chat_service.ChatDomainError as exc:
        return _domain_error_response(exc)
    return _render_chat(selected_user)


@chat.get("/contacts")
@login_required
@limiter.limit("60 per minute")
@limiter.limit("180 per minute", key_func=ip_rate_limit_key)
def contact_search() -> Response:
    """Return at most twenty verified username matches for direct messaging."""
    try:
        contacts = chat_service.search_contacts(
            current_user.id,
            request.args.get("q", ""),
        )
    except chat_service.ChatDomainError as exc:
        return _json_error(
            exc,
            status_code=exc.status_code,
            code=exc.code,
        )
    return jsonify(
        {
            "contacts": [
                {
                    "id": user.id,
                    "username": user.username,
                    "conversation_url": url_for(
                        "chat.conversation",
                        user_id=user.id,
                    ),
                }
                for user in contacts
            ]
        }
    )


@chat.post("/with/<int:user_id>/messages")
@login_required
@limiter.limit("30 per minute")
@limiter.limit("100 per hour")
@limiter.limit("150 per minute", key_func=ip_rate_limit_key)
@limiter.limit("500 per hour", key_func=ip_rate_limit_key)
@limiter.limit("10 per hour", exempt_when=_chat_request_has_no_attachment)
@limiter.limit(
    "50 per hour",
    key_func=ip_rate_limit_key,
    exempt_when=_chat_request_has_no_attachment,
)
def send_message(user_id: int) -> Any:
    """Store one bounded message and optional validated image or MP4 video."""
    selected_user = None
    image_filename: str | None = None
    video_filename: str | None = None
    try:
        selected_user = chat_service.verified_recipient(
            user_id,
            current_user.id,
        )
        sender_id = int(current_user.id)
        recipient_id = int(selected_user.id)
        body = request.form.get("body", "")
        client_token = request.form.get("client_token", "")
        existing = chat_service.existing_idempotent_message(
            sender_id,
            recipient_id,
            body,
            client_token,
        )
        if existing is not None:
            message, created = existing, False
        else:
            chat_service.precheck_daily_quota(sender_id)
            # Release the read-only precheck transaction before ClamAV/PyAV
            # work. The authoritative locked quota check runs again below.
            db.session.rollback()
            image_upload = request.files.get("image")
            video_upload = request.files.get("video")
            if chat_media_service.file_was_supplied(
                image_upload
            ) and chat_media_service.file_was_supplied(video_upload):
                raise chat_service.ChatDomainError(
                    "ניתן לצרף תמונה או וידאו, אך לא את שניהם."
                )
            image_filename = chat_media_service.store_chat_image(image_upload)
            video_filename = chat_media_service.store_chat_video(video_upload)
            message, created = chat_service.send_message(
                sender_id=sender_id,
                recipient_id=recipient_id,
                body=body,
                client_token=client_token,
                image_filename=image_filename,
                video_filename=video_filename,
            )
            if not created:
                chat_media_service.remove_stored_chat_media(
                    image_filename,
                    video_filename,
                )
    except chat_media_service.ChatMediaError as exc:
        chat_media_service.remove_stored_chat_media(
            image_filename,
            video_filename,
        )
        if _prefers_json():
            return _json_error(
                exc,
                status_code=exc.status_code,
                code="invalid_chat_media",
            )
        flash(str(exc), "error")
        return _render_chat(selected_user, status_code=exc.status_code)
    except chat_service.ChatDomainError as exc:
        chat_media_service.remove_stored_chat_media(
            image_filename,
            video_filename,
        )
        return _domain_error_response(exc, selected_user=selected_user)
    except chat_service.ChatPersistenceError as exc:
        chat_media_service.remove_stored_chat_media(
            image_filename,
            video_filename,
        )
        if _prefers_json():
            return _json_error(
                exc,
                status_code=503,
                code="chat_unavailable",
            )
        flash("לא ניתן לשמור את ההודעה כרגע. נסו שוב מאוחר יותר.", "error")
        return _render_chat(selected_user, status_code=503)

    if _prefers_json():
        payload = {
            "message": _serialize_message(message),
            "created": created,
            "latest_message_id": message.id,
            "read_through_message_id": chat_service.sent_read_through_id(
                message.conversation,
                current_user.id,
            ),
        }
        response = jsonify(payload)
        response.status_code = 201 if created else 200
        return response
    flash("ההודעה נשלחה." if created else "ההודעה כבר נשמרה.", "success")
    return redirect(
        url_for(
            "chat.conversation",
            user_id=user_id,
            _anchor=f"message-{message.id}",
        )
    )


@chat.get("/with/<int:user_id>/messages")
@login_required
@limiter.limit("90 per minute")
@limiter.limit("300 per minute", key_func=ip_rate_limit_key)
def message_feed(user_id: int) -> Any:
    """Return a bounded cursor page used by no-refresh live polling."""
    try:
        selected_user = chat_service.verified_recipient(user_id, current_user.id)
        before_id = _parse_optional_positive_integer("before_id")
        after_id = _parse_optional_positive_integer("after_id")
        limit = _parse_optional_positive_integer("limit")
        if limit is not None and limit > chat_service.MAX_INCREMENTAL_MESSAGES:
            raise chat_service.ChatDomainError(
                f"ניתן לבקש עד {chat_service.MAX_INCREMENTAL_MESSAGES} הודעות."
            )
        conversation_row = chat_service.find_conversation(
            current_user.id,
            selected_user.id,
        )
        messages, has_older = chat_service.conversation_messages(
            conversation_row,
            before_id=before_id,
            after_id=after_id,
            limit=limit,
        )
    except chat_service.ChatDomainError as exc:
        return _json_error(
            exc,
            status_code=exc.status_code,
            code=exc.code,
        )
    return jsonify(
        {
            "messages": [_serialize_message(message) for message in messages],
            "has_older": has_older,
            "oldest_message_id": (
                messages[0].id if messages else (before_id or 0)
            ),
            "latest_message_id": (
                messages[-1].id if messages else (after_id or 0)
            ),
            "read_through_message_id": chat_service.sent_read_through_id(
                conversation_row,
                current_user.id,
            ),
        }
    )


@chat.post("/with/<int:user_id>/read")
@login_required
@limiter.limit("60 per minute")
@limiter.limit("180 per minute", key_func=ip_rate_limit_key)
def mark_read(user_id: int) -> Any:
    """Acknowledge only received rows through the last message the UI saw."""
    try:
        selected_user = chat_service.verified_recipient(user_id, current_user.id)
        raw_through_id = request.form.get("through_id", "")
        if (
            not raw_through_id
            or not raw_through_id.isascii()
            or not raw_through_id.isdecimal()
            or len(raw_through_id) > 10
        ):
            raise chat_service.ChatDomainError(
                "מזהה ההודעה האחרונה אינו תקין."
            )
        through_id = int(raw_through_id)
        if (
            through_id <= 0
            or through_id > chat_service.MAX_DATABASE_INTEGER
        ):
            raise chat_service.ChatDomainError(
                "מזהה ההודעה האחרונה אינו תקין."
            )
        conversation_row = chat_service.find_conversation(
            current_user.id,
            selected_user.id,
        )
        updated = chat_service.mark_conversation_read(
            conversation_row,
            current_user.id,
            through_id=through_id,
        )
    except chat_service.ChatDomainError as exc:
        return _json_error(
            exc,
            status_code=exc.status_code,
            code=exc.code,
        )
    except chat_service.ChatPersistenceError as exc:
        return _json_error(exc, status_code=503, code="chat_unavailable")
    return jsonify(
        {
            "marked_read": updated,
            "unread_count": chat_service.unread_count(current_user.id),
        }
    )


@chat.get("/unread")
@login_required
@limiter.limit("60 per minute")
@limiter.limit("180 per minute", key_func=ip_rate_limit_key)
def unread_count() -> Response:
    """Return only generic unread metadata for the navigation badge/toast."""
    summary = chat_service.unread_summary(current_user.id)
    sender_id = summary["sender_id"]
    summary["target_url"] = (
        url_for("chat.conversation", user_id=sender_id)
        if isinstance(sender_id, int)
        else url_for("chat.index")
    )
    return jsonify(summary)


@chat.post("/self/temporary-mode")
@login_required
@limiter.limit("20 per hour")
@limiter.limit("60 per hour", key_func=ip_rate_limit_key)
def set_self_temporary_mode() -> Response:
    """Apply seven-day expiry to future messages in the user's self-chat."""
    enabled = request.form.get("enabled") == "1"
    try:
        chat_service.set_self_conversation_temporary_mode(current_user.id, enabled)
    except chat_service.ChatPersistenceError:
        flash("לא ניתן לעדכן את מצב השיחה כרגע.", "error")
        response = redirect(url_for("chat.conversation", user_id=current_user.id))
        response.headers["Retry-After"] = "5"
        return response
    flash(
        "מצב זמני הופעל. הודעות חדשות יימחקו לאחר שבעה ימים."
        if enabled
        else "מצב זמני בוטל. הודעות חדשות יישמרו ללא תפוגה.",
        "success",
    )
    return redirect(url_for("chat.conversation", user_id=current_user.id))


@chat.post("/self/messages/<int:message_id>/delete")
@login_required
@limiter.limit("60 per hour")
@limiter.limit("180 per hour", key_func=ip_rate_limit_key)
def delete_self_message(message_id: int) -> Response:
    """Permanently delete one message only from the caller's self-chat."""
    try:
        image_filename, video_filename = chat_service.delete_self_message(
            current_user.id, message_id
        )
    except chat_service.ChatDomainError:
        abort(404)
    except chat_service.ChatPersistenceError:
        flash("לא ניתן למחוק את ההודעה כרגע.", "error")
        response = redirect(url_for("chat.conversation", user_id=current_user.id))
        response.headers["Retry-After"] = "5"
        return response
    chat_media_service.remove_stored_chat_media(image_filename, video_filename)
    flash("ההודעה נמחקה לצמיתות.", "success")
    return redirect(url_for("chat.conversation", user_id=current_user.id))


@chat.post("/self/clear")
@login_required
@limiter.limit("10 per hour")
@limiter.limit("30 per hour", key_func=ip_rate_limit_key)
def clear_self_conversation() -> Response:
    """Permanently remove every message from the caller's self-chat."""
    try:
        filenames = chat_service.clear_self_conversation(current_user.id)
    except chat_service.ChatPersistenceError:
        flash("לא ניתן למחוק את ההודעות כרגע.", "error")
        response = redirect(url_for("chat.conversation", user_id=current_user.id))
        response.headers["Retry-After"] = "5"
        return response
    for image_filename, video_filename in filenames:
        chat_media_service.remove_stored_chat_media(image_filename, video_filename)
    flash("כל ההודעות בשיחה העצמית נמחקו לצמיתות.", "success")
    return redirect(url_for("chat.conversation", user_id=current_user.id))


@chat.get("/media/<int:message_id>")
@login_required
@limiter.limit("240 per minute")
@limiter.limit("600 per minute", key_func=ip_rate_limit_key)
def media(message_id: int) -> Response:
    """Serve an attachment only when the viewer is a message participant."""
    if message_id > chat_service.MAX_DATABASE_INTEGER:
        abort(404)
    message = ChatMessage.query.filter_by(id=message_id).first()
    if (
        message is None
        or (message.expires_at is not None and message.expires_at <= datetime.utcnow())
        or current_user.id not in {
        message.sender_id,
        message.recipient_id,
        }
    ):
        abort(404)
    filename = message.image_filename or message.video_filename
    mimetype = chat_media_service.stored_media_mimetype(filename)
    if filename is None or mimetype is None:
        abort(404)
    response = send_from_directory(
        current_app.config["CHAT_UPLOAD_DIR"],
        filename,
        mimetype=mimetype,
        max_age=0,
        conditional=True,
    )
    response.headers["Cache-Control"] = "private, no-store, max-age=0"
    return response
