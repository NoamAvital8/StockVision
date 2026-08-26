"""End-to-end behavior and abuse controls for private direct messaging."""

from __future__ import annotations

import io
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from uuid import uuid4

import pytest
from flask import Flask
from flask.testing import FlaskClient
from werkzeug.test import TestResponse

from website import create_app, db
from website.chat_models import ChatConversation, ChatMessage, ChatMessageCreation
from website.models import AdminUser, NotificationDelivery, NotificationEvent, utc_now
from website.services import (
    chat_media_service,
    chat_service,
    notification_service,
)
from sqlalchemy.exc import SQLAlchemyError

from .helpers import create_user, login_as


JSON_HEADERS = {"Accept": "application/json"}


def _send(
    client: FlaskClient,
    recipient_id: int,
    body: str,
    *,
    token: str | None = None,
) -> TestResponse:
    return client.post(
        f"/chat/with/{recipient_id}/messages",
        data={"body": body, "client_token": token or str(uuid4())},
        headers=JSON_HEADERS,
    )


def _force_authenticated_session(client: FlaskClient, user_id: int) -> None:
    """Authenticate a synthetic client without consuming the login IP budget."""
    with client.session_transaction() as session:
        session["_user_id"] = str(user_id)
        session["_fresh"] = True
        session["stockvision_session_version"] = 0


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/chat"),
        ("get", "/chat/with/1"),
        ("get", "/chat/contacts?q=user"),
        ("get", "/chat/with/1/messages"),
        ("post", "/chat/with/1/messages"),
        ("post", "/chat/with/1/read"),
        ("get", "/chat/unread"),
        ("get", "/chat/media/1"),
    ],
)
def test_every_chat_route_requires_authentication(
    client: FlaskClient,
    method: str,
    path: str,
) -> None:
    response = getattr(client, method)(path, headers=JSON_HEADERS)
    assert response.status_code in {302, 401}


def test_send_history_privacy_pagination_and_incremental_feed(
    app: Flask,
) -> None:
    """Only the pair sees a bounded, durable history with cursor pagination."""
    sender = create_user(app, "ChatHistorySender")
    recipient = create_user(app, "ChatHistoryRecipient")
    outsider = create_user(app, "ChatHistoryOutsider")
    sender_client = app.test_client()
    recipient_client = app.test_client()
    outsider_client = app.test_client()
    login_as(sender_client, sender.username)
    login_as(recipient_client, recipient.username)
    login_as(outsider_client, outsider.username)

    first = _send(sender_client, recipient.id, "first private message")
    assert first.status_code == 201
    first_id = first.get_json()["message"]["id"]

    with app.app_context():
        conversation = ChatConversation.query.one()
        for index in range(54):
            db.session.add(
                ChatMessage(
                    conversation_id=conversation.id,
                    sender_id=sender.id,
                    recipient_id=recipient.id,
                    client_token=str(uuid4()),
                    body=f"history-{index:02d}",
                )
            )
        db.session.commit()
        all_ids = [row.id for row in ChatMessage.query.order_by(ChatMessage.id).all()]

    sender_page = sender_client.get(
        f"/chat/with/{recipient.id}/messages",
        headers=JSON_HEADERS,
    )
    recipient_page = recipient_client.get(
        f"/chat/with/{sender.id}/messages",
        headers=JSON_HEADERS,
    )
    assert sender_page.status_code == recipient_page.status_code == 200
    sender_payload = sender_page.get_json()
    assert [row["id"] for row in sender_payload["messages"]] == all_ids[-50:]
    assert sender_payload["has_older"] is True
    assert sender_payload["messages"][-1]["is_mine"] is True
    assert recipient_page.get_json()["messages"][-1]["is_mine"] is False

    older = sender_client.get(
        f"/chat/with/{recipient.id}/messages",
        query_string={"before_id": all_ids[-50], "limit": 50},
        headers=JSON_HEADERS,
    )
    assert older.status_code == 200
    assert [row["id"] for row in older.get_json()["messages"]] == all_ids[:-50]

    outsider_view = outsider_client.get(
        f"/chat/with/{sender.id}/messages",
        headers=JSON_HEADERS,
    )
    assert outsider_view.status_code == 200
    assert outsider_view.get_json()["messages"] == []
    assert "first private message" not in outsider_client.get(
        f"/chat/with/{sender.id}"
    ).get_data(as_text=True)

    newest = _send(sender_client, recipient.id, "incremental private message")
    assert newest.status_code == 201
    incremental = recipient_client.get(
        f"/chat/with/{sender.id}/messages",
        query_string={"after_id": all_ids[-1]},
        headers=JSON_HEADERS,
    )
    rows = incremental.get_json()["messages"]
    assert len(rows) == 1
    assert rows[0]["body"] == "incremental private message"
    assert first_id == all_ids[0]
    assert sender_page.headers["Cache-Control"].startswith("private, no-store")


def test_admin_has_no_private_history_bypass(app: Flask) -> None:
    """Administrative status does not reveal another pair's message body."""
    sender = create_user(app, "PrivatePairSender")
    recipient = create_user(app, "PrivatePairRecipient")
    administrator = create_user(app, "PrivateChatAdmin")
    with app.app_context():
        db.session.add(
            AdminUser(user_id=administrator.id, email=administrator.email)
        )
        db.session.commit()

    sender_client = app.test_client()
    admin_client = app.test_client()
    login_as(sender_client, sender.username)
    login_as(admin_client, administrator.username)
    assert _send(sender_client, recipient.id, "administrators cannot read this").status_code == 201

    response = admin_client.get(
        f"/chat/with/{sender.id}/messages",
        headers=JSON_HEADERS,
    )
    assert response.status_code == 200
    assert response.get_json()["messages"] == []
    assert "administrators cannot read this" not in admin_client.get(
        f"/chat/with/{sender.id}"
    ).get_data(as_text=True)


def test_recipient_and_cursor_validation_return_defined_errors(app: Flask) -> None:
    """Reject self, unavailable users, malformed UUIDs, and oversized cursors."""
    sender = create_user(app, "ChatValidationSender")
    unverified = create_user(app, "ChatUnverifiedRecipient", verified=False)
    client = app.test_client()
    login_as(client, sender.username)

    assert _send(client, sender.id, "self message").status_code == 400
    assert _send(client, 999_999, "missing recipient").status_code == 404
    assert _send(client, unverified.id, "unverified recipient").status_code == 404
    malformed_token = _send(
        client,
        unverified.id + 1_000_000,
        "invalid token",
        token="not-a-uuid",
    )
    assert malformed_token.status_code == 404

    recipient = create_user(app, "ChatValidationRecipient")
    assert _send(
        client,
        recipient.id,
        "invalid token",
        token="not-a-uuid",
    ).status_code == 400
    for query in (
        {"after_id": "not-a-number"},
        {"before_id": "0"},
        {"before_id": "1", "after_id": "2"},
        {"limit": "101"},
    ):
        response = client.get(
            f"/chat/with/{recipient.id}/messages",
            query_string=query,
            headers=JSON_HEADERS,
        )
        assert response.status_code == 400

    huge_integer = "9" * 100
    assert client.get(
        f"/chat/with/{huge_integer}/messages",
        headers=JSON_HEADERS,
    ).status_code == 404
    assert client.get(
        f"/chat/with/{recipient.id}/messages",
        query_string={"after_id": huge_integer},
        headers=JSON_HEADERS,
    ).status_code == 400
    assert client.post(
        f"/chat/with/{recipient.id}/read",
        data={"through_id": huge_integer},
        headers=JSON_HEADERS,
    ).status_code == 400
    assert client.get(
        f"/chat/media/{huge_integer}",
        headers=JSON_HEADERS,
    ).status_code == 404


def test_contact_search_is_verified_escaped_and_bounded(app: Flask) -> None:
    """Any verified user remains reachable without unbounded user enumeration."""
    viewer = create_user(app, "ChatSearchViewer")
    for index in range(25):
        create_user(app, f"ChatSearchTarget{index:02d}")
    create_user(app, "ChatSearchHidden", verified=False)
    client = app.test_client()
    login_as(client, viewer.username)

    matches = client.get(
        "/chat/contacts",
        query_string={"q": "ChatSearchTarget"},
        headers=JSON_HEADERS,
    )
    payload = matches.get_json()
    assert matches.status_code == 200
    assert len(payload["contacts"]) == 20
    assert all(
        contact["conversation_url"].startswith("/chat/with/")
        for contact in payload["contacts"]
    )
    assert client.get(
        "/chat/contacts",
        query_string={"q": "%"},
        headers=JSON_HEADERS,
    ).get_json()["contacts"] == []
    assert client.get(
        "/chat/contacts",
        query_string={"q": "x" * 31},
        headers=JSON_HEADERS,
    ).status_code == 400


def test_message_body_boundaries_return_defined_status_codes(app: Flask) -> None:
    sender = create_user(app, "ChatBodySender")
    recipient = create_user(app, "ChatBodyRecipient")
    client = app.test_client()
    login_as(client, sender.username)

    assert _send(client, recipient.id, "x").status_code == 201
    assert _send(client, recipient.id, "y" * 2000).status_code == 201
    assert _send(client, recipient.id, "z" * 2001).status_code == 413
    assert _send(client, recipient.id, "   ").status_code == 400

    with app.app_context():
        assert ChatMessage.query.count() == 2
        assert ChatMessageCreation.query.count() == 2


def test_client_token_retry_is_idempotent_and_conflicting_reuse_is_409(
    app: Flask,
) -> None:
    sender = create_user(app, "ChatRetrySender")
    recipient = create_user(app, "ChatRetryRecipient")
    client = app.test_client()
    login_as(client, sender.username)
    token = str(uuid4())

    first = _send(client, recipient.id, "send exactly once", token=token)
    retry = _send(client, recipient.id, "send exactly once", token=token)
    conflict = _send(client, recipient.id, "different body", token=token)

    assert first.status_code == 201
    assert retry.status_code == 200
    assert retry.get_json()["created"] is False
    assert retry.get_json()["message"]["id"] == first.get_json()["message"]["id"]
    assert conflict.status_code == 409
    with app.app_context():
        assert ChatMessage.query.count() == 1
        assert ChatMessageCreation.query.count() == 1


def test_unread_and_explicit_read_acknowledgement_touch_only_received_rows(
    app: Flask,
) -> None:
    first = create_user(app, "ChatReadFirst")
    second = create_user(app, "ChatReadSecond")
    first_client = app.test_client()
    second_client = app.test_client()
    login_as(first_client, first.username)
    login_as(second_client, second.username)

    received = _send(first_client, second.id, "received by second").get_json()["message"]
    sent = _send(second_client, first.id, "sent by second").get_json()["message"]
    unread = second_client.get("/chat/unread", headers=JSON_HEADERS)
    assert unread.status_code == 200
    assert unread.get_json()["unread_count"] == 1
    assert "body" not in unread.get_json()
    assert "received by second" not in unread.get_data(as_text=True)

    marked = second_client.post(
        f"/chat/with/{first.id}/read",
        data={"through_id": received["id"]},
        headers=JSON_HEADERS,
    )
    assert marked.status_code == 200
    assert marked.get_json() == {"marked_read": 1, "unread_count": 0}

    with app.app_context():
        assert db.session.get(ChatMessage, received["id"]).read_at is not None
        assert db.session.get(ChatMessage, sent["id"]).read_at is None


def test_empty_snapshot_cannot_acknowledge_a_message_that_arrived_after_it(
    app: Flask,
) -> None:
    """A missing visible-message boundary must never mark a raced message read."""
    sender = create_user(app, "ChatReadRaceSender")
    recipient = create_user(app, "ChatReadRaceRecipient")
    sender_client = app.test_client()
    recipient_client = app.test_client()
    login_as(sender_client, sender.username)
    login_as(recipient_client, recipient.username)

    message_id = _send(
        sender_client,
        recipient.id,
        "arrived after the recipient rendered an empty snapshot",
    ).get_json()["message"]["id"]
    missing_boundary = recipient_client.post(
        f"/chat/with/{sender.id}/read",
        headers=JSON_HEADERS,
    )

    assert missing_boundary.status_code == 400
    with app.app_context():
        assert db.session.get(ChatMessage, message_id).read_at is None

    unread = recipient_client.get("/chat/unread", headers=JSON_HEADERS)
    assert unread.get_json()["unread_count"] == 1


def test_mark_read_database_failure_is_a_defined_503(
    app: Flask,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Map an update failure to the documented availability response."""
    sender = create_user(app, "ChatReadFailureSender")
    recipient = create_user(app, "ChatReadFailureRecipient")
    sender_client = app.test_client()
    recipient_client = app.test_client()
    login_as(sender_client, sender.username)
    login_as(recipient_client, recipient.username)
    message_id = _send(
        sender_client,
        recipient.id,
        "keep unread after the failed acknowledgement",
    ).get_json()["message"]["id"]

    with app.app_context():
        query_class = type(ChatMessage.query)

    def fail_update(query: object, *args: object, **kwargs: object) -> int:
        del query, args, kwargs
        raise SQLAlchemyError("forced read update failure")

    monkeypatch.setattr(query_class, "update", fail_update)
    response = recipient_client.post(
        f"/chat/with/{sender.id}/read",
        data={"through_id": str(message_id)},
        headers=JSON_HEADERS,
    )

    assert response.status_code == 503
    assert response.get_json()["error"] == "chat_unavailable"
    with app.app_context():
        assert db.session.get(ChatMessage, message_id).read_at is None


def test_message_persistence_log_never_contains_private_body(
    app: Flask,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Database diagnostics identify an error class without logging DM text."""
    sender = create_user(app, "ChatPrivateLogSender")
    recipient = create_user(app, "ChatPrivateLogRecipient")
    client = app.test_client()
    login_as(client, sender.username)
    with app.app_context():
        session_class = type(db.session())

    def fail_commit(session: object) -> None:
        del session
        raise SQLAlchemyError("forced private chat commit failure")

    monkeypatch.setattr(session_class, "commit", fail_commit)
    private_body = "confidential merger estimate must stay outside logs"
    response = _send(client, recipient.id, private_body)

    assert response.status_code == 503
    assert private_body not in caplog.text
    with app.app_context():
        assert ChatMessage.query.count() == 0


def test_subscribed_recipient_gets_generic_web_push_without_email_or_body_leak(
    app: Flask,
) -> None:
    sender = create_user(app, "ChatPushSender")
    recipient = create_user(app, "ChatPushRecipient")
    with app.app_context():
        notification_service.register_push_subscription(
            recipient.id,
            "https://push.example.test/chat-recipient",
            "p" * 64,
            "a" * 24,
        )
    client = app.test_client()
    login_as(client, sender.username)
    private_body = "private earnings estimate must never enter the outbox"

    assert _send(client, recipient.id, private_body).status_code == 201

    with app.app_context():
        event = NotificationEvent.query.one()
        delivery = NotificationDelivery.query.one()
        assert event.user_id == recipient.id
        assert event.event_type == notification_service.CHAT_MESSAGE_EVENT
        assert event.source_type == "chat_message"
        assert private_body not in event.body
        assert private_body not in str(event.payload)
        assert event.target_url.startswith(f"/chat/with/{sender.id}")
        assert delivery.channel == notification_service.WEB_PUSH_CHANNEL
        assert NotificationDelivery.query.filter_by(channel="email").count() == 0


def test_chat_without_push_subscription_uses_polling_and_never_email(
    app: Flask,
) -> None:
    """Persist unread history without creating an email fallback outbox row."""
    sender = create_user(app, "ChatPollingSender")
    recipient = create_user(app, "ChatPollingRecipient")
    sender_client = app.test_client()
    recipient_client = app.test_client()
    login_as(sender_client, sender.username)
    login_as(recipient_client, recipient.username)

    response = _send(sender_client, recipient.id, "poll this private message")

    assert response.status_code == 201
    assert recipient_client.get("/chat/unread", headers=JSON_HEADERS).get_json()[
        "unread_count"
    ] == 1
    with app.app_context():
        assert NotificationEvent.query.count() == 0
        assert NotificationDelivery.query.count() == 0


def test_durable_rolling_quota_returns_429_and_retry_after(app: Flask) -> None:
    sender = create_user(app, "ChatQuotaSender")
    recipient = create_user(app, "ChatQuotaRecipient")
    moment = utc_now()
    with app.app_context():
        db.session.add_all(
            [
                ChatMessageCreation(
                    user_id=sender.id,
                    message_id=None,
                    created_at=moment - timedelta(minutes=index),
                )
                for index in range(chat_service.MAX_MESSAGES_PER_24_HOURS)
            ]
        )
        db.session.commit()
    client = app.test_client()
    login_as(client, sender.username)

    response = _send(client, recipient.id, "one message beyond the durable cap")

    assert response.status_code == 429
    assert int(response.headers["Retry-After"]) >= 1
    assert response.get_json()["error"] == "chat_quota_exceeded"
    with app.app_context():
        assert ChatMessage.query.count() == 0
        assert ChatMessageCreation.query.count() == 200


def test_exhausted_daily_quota_rejects_before_attachment_validation(
    app: Flask,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Do not spend image/video parser or scanner work on an exhausted sender."""
    sender = create_user(app, "ChatQuotaMediaSender")
    recipient = create_user(app, "ChatQuotaMediaRecipient")
    with app.app_context():
        db.session.add_all(
            [
                ChatMessageCreation(
                    user_id=sender.id,
                    created_at=utc_now(),
                )
                for _ in range(chat_service.MAX_MESSAGES_PER_24_HOURS)
            ]
        )
        db.session.commit()

    def unexpected_image_validation(file_storage: object) -> str:
        del file_storage
        raise AssertionError("quota precheck must run before image validation")

    monkeypatch.setattr(
        chat_media_service,
        "store_chat_image",
        unexpected_image_validation,
    )
    client = app.test_client()
    login_as(client, sender.username)
    response = client.post(
        f"/chat/with/{recipient.id}/messages",
        data={
            "body": "this attachment must not be inspected",
            "client_token": str(uuid4()),
            "image": (io.BytesIO(b"not inspected"), "ignored.png", "image/png"),
        },
        content_type="multipart/form-data",
        headers=JSON_HEADERS,
    )

    assert response.status_code == 429
    assert int(response.headers["Retry-After"]) >= 1


def _rate_limited_chat_app(label: str) -> Flask:
    return create_app(
        {
            "TESTING": True,
            "LIVE_PREDICTIONS_ENABLED": False,
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "RATELIMIT_ENABLED": True,
            "RATELIMIT_KEY_PREFIX": f"chat-{label}-{uuid4().hex}",
        }
    )


def test_chat_send_has_a_real_per_user_minute_limit() -> None:
    application = _rate_limited_chat_app("user")
    sender = create_user(application, "ChatUserRateSender")
    recipient = create_user(application, "ChatUserRateRecipient")
    client = application.test_client()
    login_as(client, sender.username)

    responses = [
        _send(client, recipient.id, " ", token=str(uuid4()))
        for _ in range(31)
    ]

    assert [response.status_code for response in responses[:30]] == [400] * 30
    assert responses[30].status_code == 429


def test_chat_attachment_parser_has_a_tighter_per_user_budget() -> None:
    """Repeated rejected media cannot consume parser/scanner work at text rates."""
    application = _rate_limited_chat_app("attachment-user")
    sender = create_user(application, "ChatMediaRateSender")
    recipient = create_user(application, "ChatMediaRateRecipient")
    client = application.test_client()
    login_as(client, sender.username)

    responses = [
        client.post(
            f"/chat/with/{recipient.id}/messages",
            data={
                "body": "rejected attachment",
                "client_token": str(uuid4()),
                "image": (io.BytesIO(b"text"), f"payload-{index}.txt", "text/plain"),
            },
            content_type="multipart/form-data",
            headers=JSON_HEADERS,
        )
        for index in range(11)
    ]

    assert [response.status_code for response in responses[:10]] == [415] * 10
    assert responses[10].status_code == 429


def test_chat_send_ip_limit_aggregates_multiple_authenticated_users() -> None:
    application = _rate_limited_chat_app("ip")
    recipient = create_user(application, "ChatIpRateRecipient")
    clients: list[FlaskClient] = []
    for index in range(7):
        sender = create_user(application, f"ChatIpSender{index}")
        sender_client = application.test_client()
        _force_authenticated_session(sender_client, sender.id)
        clients.append(sender_client)

    first_150 = [
        _send(clients[index // 25], recipient.id, " ")
        for index in range(150)
    ]
    over_limit = _send(clients[6], recipient.id, " ")

    assert [response.status_code for response in first_150] == [400] * 150
    assert over_limit.status_code == 429


def test_locked_send_path_executes_on_postgresql(app: Flask) -> None:
    """Exercise the real PostgreSQL ``FOR UPDATE`` path in CI and Compose."""
    with app.app_context():
        if db.engine.dialect.name != "postgresql":
            pytest.skip("PostgreSQL-specific lock regression")
    sender = create_user(app, "ChatPostgresSender")
    recipient = create_user(app, "ChatPostgresRecipient")

    with app.app_context():
        message, created = chat_service.send_message(
            sender_id=sender.id,
            recipient_id=recipient.id,
            body="PostgreSQL participant locking succeeds",
            client_token=str(uuid4()),
        )

        assert created is True
        assert message.id is not None
        assert ChatConversation.query.count() == 1


def test_postgresql_concurrent_quota_boundary_allows_only_the_200th_send(
    app: Flask,
) -> None:
    """Serialize simultaneous 200th/201st attempts across two DB connections."""
    with app.app_context():
        if db.engine.dialect.name != "postgresql":
            pytest.skip("PostgreSQL-specific concurrent quota regression")
    sender = create_user(app, "ChatConcurrentQuotaSender")
    recipient = create_user(app, "ChatConcurrentQuotaRecipient")
    with app.app_context():
        db.session.add_all(
            [
                ChatMessageCreation(
                    user_id=sender.id,
                    message_id=None,
                    created_at=utc_now(),
                )
                for _ in range(chat_service.MAX_MESSAGES_PER_24_HOURS - 1)
            ]
        )
        db.session.commit()
        db.session.remove()

    start = Barrier(2)

    def attempt_send(index: int) -> str:
        with app.app_context():
            start.wait(timeout=10)
            try:
                _, created = chat_service.send_message(
                    sender_id=sender.id,
                    recipient_id=recipient.id,
                    body=f"concurrent quota attempt {index}",
                    client_token=str(uuid4()),
                )
                return "created" if created else "retried"
            except chat_service.ChatQuotaError:
                return "quota"
            finally:
                db.session.remove()

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = sorted(executor.map(attempt_send, (1, 2)))

    assert outcomes == ["created", "quota"]
    with app.app_context():
        assert ChatMessageCreation.query.filter_by(user_id=sender.id).count() == 200
        assert ChatMessage.query.count() == 1
