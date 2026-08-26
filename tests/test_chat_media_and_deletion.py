"""Private attachment handling and account-deletion cleanup for chat."""

from __future__ import annotations

import io
import os
import struct
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import av
import pytest
from flask import Flask
from flask.testing import FlaskClient
from PIL import Image
from werkzeug.test import TestResponse
from sqlalchemy.exc import SQLAlchemyError

from website import db
from website.chat_models import ChatConversation, ChatMessage, ChatMessageCreation
from website.models import AdminUser, NotificationDelivery, NotificationEvent, User
from website.services import (
    account_service,
    chat_media_service,
    notification_service,
)

from .helpers import DEFAULT_PASSWORD, create_user, login_as


JSON_HEADERS = {"Accept": "application/json"}


@pytest.fixture(autouse=True)
def isolate_chat_upload_storage(
    app: Flask,
    tmp_path: Path,
) -> Path:
    upload_dir = tmp_path / "chat_uploads"
    upload_dir.mkdir()
    app.config["CHAT_UPLOAD_DIR"] = str(upload_dir)
    return upload_dir


def _tiny_png_bytes() -> bytes:
    return (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00"
        b"\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
    )


def _tiny_mp4_bytes() -> bytes:
    output = io.BytesIO()
    with av.open(output, mode="w", format="mp4") as container:
        stream = container.add_stream("libx264", rate=1)
        stream.width = 16
        stream.height = 16
        stream.pix_fmt = "yuv420p"
        frame = av.VideoFrame(16, 16, "yuv420p")
        for plane in frame.planes:
            plane.update(bytes(plane.buffer_size))
        for packet in stream.encode(frame):
            container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    return output.getvalue()


def _animated_gif_bytes() -> bytes:
    output = io.BytesIO()
    frames = [
        Image.new("RGB", (2, 2), color=(255, 0, 0)),
        Image.new("RGB", (2, 2), color=(0, 0, 255)),
    ]
    frames[0].save(
        output,
        format="GIF",
        save_all=True,
        append_images=frames[1:],
        duration=20,
        loop=0,
    )
    return output.getvalue()


def _truncated_gif_parser_failure_bytes() -> bytes:
    """Return a GIF prefix that opens but fails during bounded frame inspection."""
    output = io.BytesIO()
    frames = [
        Image.new("RGB", (8, 8), color=(255, 0, 0)),
        Image.new("RGB", (8, 8), color=(0, 0, 255)),
        Image.new("RGB", (8, 8), color=(0, 255, 0)),
    ]
    frames[0].save(
        output,
        format="GIF",
        save_all=True,
        append_images=frames[1:],
        duration=20,
        loop=0,
    )
    complete = output.getvalue()
    for end in range(1, len(complete)):
        candidate = complete[:end]
        try:
            with Image.open(io.BytesIO(candidate)) as image:
                _ = image.n_frames
                image.verify()
        except (EOFError, IndexError, struct.error):
            return candidate
        except (OSError, SyntaxError, ValueError):
            continue
    raise AssertionError("Pillow produced no truncated GIF frame-parser failure")


def _multipart_send(
    client: FlaskClient,
    recipient_id: int,
    *,
    body: str = "message with attachment",
    image: tuple[io.BytesIO, str, str] | None = None,
    video: tuple[io.BytesIO, str, str] | None = None,
) -> TestResponse:
    data: dict[str, object] = {
        "body": body,
        "client_token": str(uuid4()),
    }
    if image is not None:
        data["image"] = image
    if video is not None:
        data["video"] = video
    return client.post(
        f"/chat/with/{recipient_id}/messages",
        data=data,
        content_type="multipart/form-data",
        headers=JSON_HEADERS,
    )


@pytest.mark.parametrize(
    ("kind", "payload", "filename", "mimetype", "expected_mimetype"),
    [
        ("image", _tiny_png_bytes(), "private.png", "image/png", "image/png"),
        ("video", None, "private.mp4", "video/mp4", "video/mp4"),
    ],
)
def test_attachment_is_reference_checked_participant_only_and_never_cached(
    app: Flask,
    kind: str,
    payload: bytes | None,
    filename: str,
    mimetype: str,
    expected_mimetype: str,
) -> None:
    sender = create_user(app, f"MediaSender{kind}")
    recipient = create_user(app, f"MediaRecipient{kind}")
    outsider = create_user(app, f"MediaOutsider{kind}")
    administrator = create_user(app, f"MediaAdmin{kind}")
    with app.app_context():
        db.session.add(
            AdminUser(user_id=administrator.id, email=administrator.email)
        )
        db.session.commit()

    sender_client = app.test_client()
    recipient_client = app.test_client()
    outsider_client = app.test_client()
    administrator_client = app.test_client()
    login_as(sender_client, sender.username)
    login_as(recipient_client, recipient.username)
    login_as(outsider_client, outsider.username)
    login_as(administrator_client, administrator.username)
    raw_bytes = payload if payload is not None else _tiny_mp4_bytes()
    attachment = (io.BytesIO(raw_bytes), filename, mimetype)

    response = _multipart_send(
        sender_client,
        recipient.id,
        **{kind: attachment},
    )
    assert response.status_code == 201
    message_id = response.get_json()["message"]["id"]
    media_url = f"/chat/media/{message_id}"

    for authorized_client in (sender_client, recipient_client):
        served = authorized_client.get(media_url)
        assert served.status_code == 200
        assert served.mimetype == expected_mimetype
        assert served.data == raw_bytes
        assert served.headers["Cache-Control"].startswith("private, no-store")
        assert served.headers["Pragma"] == "no-cache"

    assert outsider_client.get(media_url).status_code == 404
    assert administrator_client.get(media_url).status_code == 404


def test_image_and_video_are_mutually_exclusive_before_any_file_is_written(
    app: Flask,
    isolate_chat_upload_storage: Path,
) -> None:
    sender = create_user(app, "ChatXorSender")
    recipient = create_user(app, "ChatXorRecipient")
    client = app.test_client()
    login_as(client, sender.username)

    response = _multipart_send(
        client,
        recipient.id,
        image=(io.BytesIO(_tiny_png_bytes()), "photo.png", "image/png"),
        video=(io.BytesIO(_tiny_mp4_bytes()), "clip.mp4", "video/mp4"),
    )

    assert response.status_code == 400
    assert list(isolate_chat_upload_storage.iterdir()) == []
    with app.app_context():
        assert ChatMessage.query.count() == 0
        assert ChatMessageCreation.query.count() == 0


@pytest.mark.parametrize(
    ("payload", "filename", "status"),
    [
        (b"not a real image", "corrupt.png", 422),
        (_tiny_png_bytes(), "wrong.jpg", 415),
        (b"", "empty.png", 400),
    ],
)
def test_image_content_validation_rejects_corrupt_mismatched_and_empty_files(
    app: Flask,
    isolate_chat_upload_storage: Path,
    payload: bytes,
    filename: str,
    status: int,
) -> None:
    sender = create_user(app, f"ChatImageReject{status}{len(payload)}")
    recipient = create_user(app, f"ChatImagePeer{status}{len(payload)}")
    client = app.test_client()
    login_as(client, sender.username)

    response = _multipart_send(
        client,
        recipient.id,
        image=(io.BytesIO(payload), filename, "image/png"),
    )

    assert response.status_code == status
    assert list(isolate_chat_upload_storage.iterdir()) == []


def test_animated_image_is_rejected_before_recipient_decode_amplification(
    app: Flask,
    isolate_chat_upload_storage: Path,
) -> None:
    """A small multi-frame file cannot expand into unbounded decode work."""
    sender = create_user(app, "ChatAnimatedImageSender")
    recipient = create_user(app, "ChatAnimatedImageRecipient")
    client = app.test_client()
    login_as(client, sender.username)

    response = _multipart_send(
        client,
        recipient.id,
        image=(io.BytesIO(_animated_gif_bytes()), "animation.gif", "image/gif"),
    )

    assert response.status_code == 422
    assert list(isolate_chat_upload_storage.iterdir()) == []
    with app.app_context():
        assert ChatMessage.query.count() == 0


def test_truncated_animated_image_parser_failure_returns_422(
    app: Flask,
    isolate_chat_upload_storage: Path,
) -> None:
    """Malformed GIF frame metadata is a client error, never an HTTP 500."""
    sender = create_user(app, "ChatTruncatedGifSender")
    recipient = create_user(app, "ChatTruncatedGifRecipient")
    client = app.test_client()
    login_as(client, sender.username)

    response = _multipart_send(
        client,
        recipient.id,
        image=(
            io.BytesIO(_truncated_gif_parser_failure_bytes()),
            "truncated-animation.gif",
            "image/gif",
        ),
    )

    assert response.status_code == 422
    assert response.get_json()["error"] == "invalid_chat_media"
    assert list(isolate_chat_upload_storage.iterdir()) == []
    with app.app_context():
        assert ChatMessage.query.count() == 0


def test_unicode_image_filename_keeps_its_valid_original_suffix(
    app: Flask,
    isolate_chat_upload_storage: Path,
) -> None:
    """Hebrew stems are accepted while content and suffix still must agree."""
    sender = create_user(app, "ChatUnicodeImageSender")
    recipient = create_user(app, "ChatUnicodeImageRecipient")
    client = app.test_client()
    login_as(client, sender.username)

    response = _multipart_send(
        client,
        recipient.id,
        image=(io.BytesIO(_tiny_png_bytes()), "תמונה.png", "image/png"),
    )

    assert response.status_code == 201
    with app.app_context():
        stored_name = ChatMessage.query.one().image_filename
    assert stored_name is not None
    assert stored_name.endswith(".png")
    assert (isolate_chat_upload_storage / stored_name).is_file()


@pytest.mark.parametrize(
    ("field", "filename", "mimetype", "payload", "config_name", "config_value", "status"),
    [
        ("image", "payload.txt", "text/plain", b"text", None, None, 415),
        ("image", "large.png", "image/png", b"x" * 65, "CHAT_IMAGE_MAX_BYTES", 64, 413),
        ("video", "payload.avi", "video/x-msvideo", b"video", None, None, 415),
        ("video", "large.mp4", "video/mp4", b"x" * 65, "CHAT_VIDEO_MAX_BYTES", 64, 413),
    ],
)
def test_attachment_type_and_size_failures_have_specific_http_statuses(
    app: Flask,
    isolate_chat_upload_storage: Path,
    field: str,
    filename: str,
    mimetype: str,
    payload: bytes,
    config_name: str | None,
    config_value: int | None,
    status: int,
) -> None:
    sender = create_user(app, f"Reject{field}{status}")
    recipient = create_user(app, f"RejectPeer{field}{status}")
    if config_name is not None:
        app.config[config_name] = config_value
    client = app.test_client()
    login_as(client, sender.username)

    response = _multipart_send(
        client,
        recipient.id,
        **{field: (io.BytesIO(payload), filename, mimetype)},
    )

    assert response.status_code == status
    assert list(isolate_chat_upload_storage.iterdir()) == []
    with app.app_context():
        assert ChatMessage.query.count() == 0


@pytest.mark.parametrize("delete_sender", [True, False])
def test_account_deletion_removes_private_chat_media_and_outbox_atomically(
    app: Flask,
    isolate_chat_upload_storage: Path,
    delete_sender: bool,
) -> None:
    sender = create_user(app, f"DeleteChatSender{int(delete_sender)}")
    recipient = create_user(app, f"DeleteChatRecipient{int(delete_sender)}")
    with app.app_context():
        notification_service.register_push_subscription(
            recipient.id,
            f"https://push.example.test/delete-chat-{int(delete_sender)}",
            "p" * 64,
            "a" * 24,
        )
    client = app.test_client()
    login_as(client, sender.username)
    creation = _multipart_send(
        client,
        recipient.id,
        image=(io.BytesIO(_tiny_png_bytes()), "account.png", "image/png"),
    )
    assert creation.status_code == 201
    with app.app_context():
        message = ChatMessage.query.one()
        stored_path = isolate_chat_upload_storage / str(message.image_filename)
        assert stored_path.is_file()
        assert NotificationEvent.query.count() == 1
        assert NotificationDelivery.query.count() == 1

        deleting = sender if delete_sender else recipient
        account_service.delete_user_account(
            deleting.id,
            DEFAULT_PASSWORD,
            deleting.username,
        )

        assert db.session.get(User, deleting.id) is None
        assert ChatConversation.query.count() == 0
        assert ChatMessage.query.count() == 0
        assert NotificationEvent.query.count() == 0
        assert NotificationDelivery.query.count() == 0
        if delete_sender:
            assert ChatMessageCreation.query.count() == 0
        else:
            retained_quota = ChatMessageCreation.query.one()
            assert retained_quota.user_id == sender.id
            assert retained_quota.message_id is None
        assert not stored_path.exists()


def test_chat_storage_reconciliation_removes_only_stale_unreferenced_media(
    app: Flask,
    isolate_chat_upload_storage: Path,
) -> None:
    """Startup cleanup retains references and fresh files while removing orphans."""
    referenced = "a" * 32 + ".png"
    orphaned = "b" * 32 + ".png"
    fresh = "c" * 32 + ".png"
    now = datetime.now(timezone.utc)
    stale_timestamp = (now - timedelta(hours=2)).timestamp()
    for filename in (referenced, orphaned, fresh):
        (isolate_chat_upload_storage / filename).write_bytes(_tiny_png_bytes())
    os.utime(isolate_chat_upload_storage / referenced, (stale_timestamp, stale_timestamp))
    os.utime(isolate_chat_upload_storage / orphaned, (stale_timestamp, stale_timestamp))

    with app.app_context():
        result = chat_media_service.reconcile_chat_storage(
            {referenced},
            now=now,
            grace_period=timedelta(hours=1),
        )

    assert result == {"images": 1, "pending": 0, "videos": 0}
    assert (isolate_chat_upload_storage / referenced).is_file()
    assert not (isolate_chat_upload_storage / orphaned).exists()
    assert (isolate_chat_upload_storage / fresh).is_file()
    with app.app_context(), pytest.raises(ValueError):
        chat_media_service.reconcile_chat_storage(
            set(),
            now=now,
            grace_period=timedelta(seconds=-1),
        )


def test_account_deletion_failure_keeps_chat_history_and_media(
    app: Flask,
    isolate_chat_upload_storage: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Do not unlink private media unless the database cascade commits."""
    sender = create_user(app, "DeleteChatRollbackSender")
    recipient = create_user(app, "DeleteChatRollbackRecipient")
    client = app.test_client()
    login_as(client, sender.username)
    creation = _multipart_send(
        client,
        recipient.id,
        image=(io.BytesIO(_tiny_png_bytes()), "rollback.png", "image/png"),
    )
    assert creation.status_code == 201

    with app.app_context():
        message = ChatMessage.query.one()
        stored_path = isolate_chat_upload_storage / str(message.image_filename)
        session_class = type(db.session())

        def fail_commit(session: object) -> None:
            del session
            raise SQLAlchemyError("forced chat deletion rollback")

        monkeypatch.setattr(session_class, "commit", fail_commit)
        with pytest.raises(account_service.AccountDeletionPersistenceError):
            account_service.delete_user_account(
                sender.id,
                DEFAULT_PASSWORD,
                sender.username,
            )

        assert db.session.get(User, sender.id) is not None
        assert ChatConversation.query.count() == 1
        assert ChatMessage.query.count() == 1
        assert stored_path.is_file()
