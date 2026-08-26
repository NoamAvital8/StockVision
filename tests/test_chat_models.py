"""Database-level invariants for private direct messaging."""

from __future__ import annotations

from uuid import uuid4

import pytest
from flask import Flask
from sqlalchemy import inspect
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError

from website import db
from website.chat_models import ChatConversation, ChatMessage, ChatMessageCreation

from .helpers import create_user


def _conversation(app: Flask) -> tuple[ChatConversation, int, int]:
    first = create_user(app, f"ChatModelA{uuid4().hex[:8]}")
    second = create_user(app, f"ChatModelB{uuid4().hex[:8]}")
    first_id, second_id = sorted((first.id, second.id))
    with app.app_context():
        conversation = ChatConversation(
            participant_one_id=first_id,
            participant_two_id=second_id,
        )
        db.session.add(conversation)
        db.session.commit()
        db.session.refresh(conversation)
        db.session.expunge(conversation)
    return conversation, first.id, second.id


def test_chat_tables_are_registered_with_runtime_metadata(app: Flask) -> None:
    """Fresh applications create every private-chat persistence table."""
    with app.app_context():
        table_names = set(inspect(db.engine).get_table_names())

    assert {
        "chat_conversation",
        "chat_message",
        "chat_message_creation",
    } <= table_names


def test_conversation_requires_one_canonical_unique_participant_pair(
    app: Flask,
) -> None:
    """The database rejects reversed and duplicate active user pairs."""
    first = create_user(app, "CanonicalChatOne")
    second = create_user(app, "CanonicalChatTwo")
    lower_id, higher_id = sorted((first.id, second.id))

    with app.app_context():
        db.session.add(
            ChatConversation(
                participant_one_id=higher_id,
                participant_two_id=lower_id,
            )
        )
        with pytest.raises(IntegrityError):
            db.session.commit()
        db.session.rollback()

        db.session.add(
            ChatConversation(
                participant_one_id=lower_id,
                participant_two_id=higher_id,
            )
        )
        db.session.commit()
        db.session.add(
            ChatConversation(
                participant_one_id=lower_id,
                participant_two_id=higher_id,
            )
        )
        with pytest.raises(IntegrityError):
            db.session.commit()
        db.session.rollback()
        assert ChatConversation.query.count() == 1


@pytest.mark.parametrize(
    "invalid_values",
    [
        {"body": ""},
        {"body": "x" * 2001},
        {"same_participant": True},
        {"image_filename": "a" * 32 + ".png", "video_filename": "b" * 32 + ".mp4"},
        {"client_token": "not-a-36-character-client-token"},
    ],
)
def test_message_database_constraints_reject_invalid_content(
    app: Flask,
    invalid_values: dict[str, object],
) -> None:
    """Storage independently enforces body, participant, media, and token limits."""
    conversation, sender_id, recipient_id = _conversation(app)
    values: dict[str, object] = {
        "conversation_id": conversation.id,
        "sender_id": sender_id,
        "recipient_id": recipient_id,
        "client_token": str(uuid4()),
        "body": "valid message",
    }
    same_participant = bool(invalid_values.get("same_participant", False))
    values.update(
        {
            key: value
            for key, value in invalid_values.items()
            if key != "same_participant"
        }
    )
    if same_participant:
        values["recipient_id"] = sender_id

    with app.app_context():
        db.session.add(ChatMessage(**values))
        with pytest.raises(IntegrityError):
            db.session.commit()
        db.session.rollback()
        assert ChatMessage.query.count() == 0


def test_sender_client_token_is_unique_for_idempotent_retries(app: Flask) -> None:
    """One sender cannot persist two messages under the same client UUID."""
    conversation, sender_id, recipient_id = _conversation(app)
    token = str(uuid4())
    with app.app_context():
        db.session.add(
            ChatMessage(
                conversation_id=conversation.id,
                sender_id=sender_id,
                recipient_id=recipient_id,
                client_token=token,
                body="first",
            )
        )
        db.session.commit()
        db.session.add(
            ChatMessage(
                conversation_id=conversation.id,
                sender_id=sender_id,
                recipient_id=recipient_id,
                client_token=token,
                body="second",
            )
        )
        with pytest.raises(IntegrityError):
            db.session.commit()
        db.session.rollback()
        assert ChatMessage.query.count() == 1


def test_quota_ledger_survives_message_deletion_with_null_source(app: Flask) -> None:
    """Deleting history cannot erase a still-active sender quota record."""
    conversation, sender_id, recipient_id = _conversation(app)
    with app.app_context():
        message = ChatMessage(
            conversation_id=conversation.id,
            sender_id=sender_id,
            recipient_id=recipient_id,
            client_token=str(uuid4()),
            body="count this send",
        )
        db.session.add(message)
        db.session.flush()
        ledger = ChatMessageCreation(user_id=sender_id, message_id=message.id)
        db.session.add(ledger)
        db.session.commit()
        ledger_id = ledger.id

        db.session.delete(message)
        db.session.commit()

        retained = db.session.get(ChatMessageCreation, ledger_id)
        assert retained is not None
        assert retained.message_id is None


def test_postgresql_conversation_lock_does_not_outer_join_users(app: Flask) -> None:
    """Keep ``FOR UPDATE`` off nullable eager-join sides on PostgreSQL."""
    with app.app_context():
        query = (
            ChatConversation.query.filter_by(
                participant_one_id=1,
                participant_two_id=2,
            )
            .with_for_update()
        )
        sql = str(
            query.statement.compile(
                dialect=postgresql.dialect(),
                compile_kwargs={"literal_binds": True},
            )
        ).upper()

    assert "FOR UPDATE" in sql
    assert " JOIN " not in sql
