"""API-key messaging and self-conversation lifecycle coverage."""

from __future__ import annotations

import hashlib
from datetime import timedelta
from uuid import uuid4

from flask import Flask

from website import db
from website.chat_models import ChatConversation, ChatMessage, ChatMessageCreation
from website.models import UserApiKey, utc_now
from website.services import api_key_service, chat_service

from .helpers import create_user, login_as


def _api_send(client, key: str, recipient: str, message: str, token: str):
    return client.post(
        "/api/v1/messages",
        headers={"Authorization": f"Bearer {key}"},
        json={
            "recipient": recipient,
            "message": message,
            "idempotency_key": token,
        },
    )


def test_account_creates_one_hashed_rotatable_and_revocable_api_key(app: Flask) -> None:
    user = create_user(app, "ApiKeyOwner")
    client = app.test_client()
    login_as(client, user.username)

    first = client.post("/account/api-key")
    assert first.status_code == 201
    page = first.get_data(as_text=True)
    marker = "sv_live_"
    start = page.index(marker)
    first_key = page[start : page.index("<", start)]
    assert len(first_key) >= 40

    with app.app_context():
        row = UserApiKey.query.filter_by(user_id=user.id).one()
        assert row.token_digest == hashlib.sha256(first_key.encode()).hexdigest()
        assert first_key not in row.token_digest
        assert UserApiKey.query.count() == 1

    second = client.post("/account/api-key")
    second_page = second.get_data(as_text=True)
    second_start = second_page.index(marker)
    second_key = second_page[second_start : second_page.index("<", second_start)]
    assert second_key != first_key
    with app.app_context():
        assert UserApiKey.query.count() == 1

    recipient = create_user(app, "ApiKeyRotationRecipient")
    assert _api_send(client, first_key, recipient.username, "old", str(uuid4())).status_code == 401
    assert _api_send(client, second_key, recipient.username, "new", str(uuid4())).status_code == 201
    assert client.post("/account/api-key/revoke").status_code == 302
    assert _api_send(client, second_key, recipient.username, "revoked", str(uuid4())).status_code == 401


def test_api_sends_text_to_another_user_and_self_with_idempotency(app: Flask) -> None:
    sender = create_user(app, "ApiMessageSender")
    recipient = create_user(app, "ApiMessageRecipient")
    with app.app_context():
        key = api_key_service.create_or_replace_key(sender.id)
    client = app.test_client()
    token = str(uuid4())

    first = _api_send(client, key, recipient.username.lower(), "API hello", token)
    assert first.status_code == 201
    assert first.get_json()["created"] is True
    retry = _api_send(client, key, recipient.username, "API hello", token)
    assert retry.status_code == 200
    assert retry.get_json()["created"] is False
    self_sent = _api_send(client, key, sender.username, "note to self", str(uuid4()))
    assert self_sent.status_code == 201
    assert self_sent.get_json()["message"]["expires_at"] is None

    with app.app_context():
        assert ChatMessage.query.count() == 2
        self_message = ChatMessage.query.filter_by(
            sender_id=sender.id, recipient_id=sender.id
        ).one()
        assert self_message.read_at is not None
        assert ChatMessageCreation.query.count() == 2


def test_api_rejects_bad_auth_payload_recipient_and_token_reuse(app: Flask) -> None:
    sender = create_user(app, "ApiValidationSender")
    recipient = create_user(app, "ApiValidationRecipient")
    with app.app_context():
        key = api_key_service.create_or_replace_key(sender.id)
    client = app.test_client()

    assert client.post("/api/v1/messages", json={}).status_code == 401
    assert client.post(
        "/api/v1/messages",
        headers={"Authorization": f"Bearer {key}"},
        data="not-json",
    ).status_code == 415
    assert _api_send(client, key, "missing-user", "hello", str(uuid4())).status_code == 404
    token = str(uuid4())
    assert _api_send(client, key, recipient.username, "first", token).status_code == 201
    assert _api_send(client, key, recipient.username, "different", token).status_code == 409


def test_self_chat_temporary_mode_affects_only_new_messages_and_purges(app: Flask) -> None:
    user = create_user(app, "TemporarySelfChat")
    client = app.test_client()
    login_as(client, user.username)

    permanent = client.post(
        f"/chat/with/{user.id}/messages",
        data={"body": "keep me", "client_token": str(uuid4())},
        headers={"Accept": "application/json"},
    )
    assert permanent.status_code == 201
    assert permanent.get_json()["message"]["expires_at"] is None
    assert client.post(
        "/chat/self/temporary-mode", data={"enabled": "1"}
    ).status_code == 302
    temporary = client.post(
        f"/chat/with/{user.id}/messages",
        data={"body": "expire me", "client_token": str(uuid4())},
        headers={"Accept": "application/json"},
    )
    assert temporary.status_code == 201
    assert temporary.get_json()["message"]["expires_at"] is not None

    with app.app_context():
        conversation = ChatConversation.query.one()
        assert conversation.participant_one_id == conversation.participant_two_id == user.id
        assert conversation.temporary_mode is True
        expiring = ChatMessage.query.filter_by(body="expire me").one()
        expiring.expires_at = utc_now() - timedelta(seconds=1)
        db.session.commit()

    page = client.get(f"/chat/with/{user.id}")
    assert page.status_code == 200
    assert "keep me" in page.get_data(as_text=True)
    assert "expire me" not in page.get_data(as_text=True)
    with app.app_context():
        assert ChatMessage.query.filter_by(body="expire me").first() is None
        assert ChatMessage.query.filter_by(body="keep me").one()
        assert ChatMessageCreation.query.count() == 2


def test_only_self_messages_can_be_permanently_deleted_or_cleared(app: Flask) -> None:
    user = create_user(app, "SelfDeleteOwner")
    other = create_user(app, "SelfDeleteOther")
    client = app.test_client()
    login_as(client, user.username)
    self_response = client.post(
        f"/chat/with/{user.id}/messages",
        data={"body": "delete self", "client_token": str(uuid4())},
        headers={"Accept": "application/json"},
    )
    other_response = client.post(
        f"/chat/with/{other.id}/messages",
        data={"body": "keep direct", "client_token": str(uuid4())},
        headers={"Accept": "application/json"},
    )
    self_id = self_response.get_json()["message"]["id"]
    other_id = other_response.get_json()["message"]["id"]
    assert client.post(f"/chat/self/messages/{other_id}/delete").status_code == 404
    assert client.post(f"/chat/self/messages/{self_id}/delete").status_code == 302
    with app.app_context():
        assert db.session.get(ChatMessage, self_id) is None
        assert db.session.get(ChatMessage, other_id) is not None
        assert ChatMessageCreation.query.filter_by(message_id=None).count() == 1

    client.post(
        f"/chat/with/{user.id}/messages",
        data={"body": "one", "client_token": str(uuid4())},
        headers={"Accept": "application/json"},
    )
    client.post(
        f"/chat/with/{user.id}/messages",
        data={"body": "two", "client_token": str(uuid4())},
        headers={"Accept": "application/json"},
    )
    assert client.post("/chat/self/clear").status_code == 302
    with app.app_context():
        assert ChatMessage.query.filter_by(sender_id=user.id, recipient_id=user.id).count() == 0
        assert db.session.get(ChatMessage, other_id) is not None
