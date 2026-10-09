"""Backward-compatible migration coverage for self-chat schema changes."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from uuid import uuid4

from website import create_app, db
from website.chat_models import ChatConversation, ChatMessage, ChatMessageCreation
from website.services import chat_service


def test_legacy_sqlite_chat_is_preserved_and_upgraded_for_self_messages(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "legacy-chat.db"
    connection = sqlite3.connect(database_path)
    connection.executescript(
        """
        PRAGMA foreign_keys=ON;
        CREATE TABLE user (
            id INTEGER PRIMARY KEY,
            username VARCHAR(30) NOT NULL UNIQUE,
            email VARCHAR(255) NOT NULL UNIQUE,
            password_hash VARCHAR(255) NOT NULL,
            email_verified_at DATETIME,
            session_version INTEGER NOT NULL DEFAULT 0,
            created_at DATETIME NOT NULL
        );
        INSERT INTO user VALUES
            (1, 'LegacyOne', 'one@example.test', 'hash', CURRENT_TIMESTAMP, 0, CURRENT_TIMESTAMP),
            (2, 'LegacyTwo', 'two@example.test', 'hash', CURRENT_TIMESTAMP, 0, CURRENT_TIMESTAMP);
        CREATE TABLE chat_conversation (
            id INTEGER PRIMARY KEY,
            participant_one_id INTEGER NOT NULL REFERENCES user(id) ON DELETE CASCADE,
            participant_two_id INTEGER NOT NULL REFERENCES user(id) ON DELETE CASCADE,
            created_at DATETIME NOT NULL,
            last_message_at DATETIME NOT NULL,
            CONSTRAINT uq_chat_conversation_participants UNIQUE
                (participant_one_id, participant_two_id),
            CONSTRAINT ck_chat_conversation_ordered_participants CHECK
                (participant_one_id < participant_two_id)
        );
        CREATE TABLE chat_message (
            id INTEGER PRIMARY KEY,
            conversation_id INTEGER NOT NULL REFERENCES chat_conversation(id) ON DELETE CASCADE,
            sender_id INTEGER NOT NULL REFERENCES user(id) ON DELETE CASCADE,
            recipient_id INTEGER NOT NULL REFERENCES user(id) ON DELETE CASCADE,
            client_token VARCHAR(36) NOT NULL,
            body TEXT NOT NULL,
            image_filename VARCHAR(80),
            video_filename VARCHAR(80),
            created_at DATETIME NOT NULL,
            read_at DATETIME,
            CONSTRAINT ck_chat_message_body_length CHECK (length(trim(body)) BETWEEN 1 AND 2000),
            CONSTRAINT ck_chat_message_distinct_participants CHECK (sender_id <> recipient_id),
            CONSTRAINT ck_chat_message_single_media CHECK (image_filename IS NULL OR video_filename IS NULL),
            CONSTRAINT ck_chat_message_client_token_length CHECK (length(client_token) = 36),
            CONSTRAINT uq_chat_message_sender_client_token UNIQUE (sender_id, client_token)
        );
        CREATE TABLE chat_message_creation (
            id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL REFERENCES user(id) ON DELETE CASCADE,
            message_id INTEGER UNIQUE REFERENCES chat_message(id) ON DELETE SET NULL,
            created_at DATETIME NOT NULL
        );
        INSERT INTO chat_conversation VALUES (1, 1, 2, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP);
        """
    )
    token = str(uuid4())
    connection.execute(
        "INSERT INTO chat_message VALUES (1, 1, 1, 2, ?, 'legacy body', NULL, NULL, CURRENT_TIMESTAMP, NULL)",
        (token,),
    )
    connection.execute(
        "INSERT INTO chat_message_creation VALUES (1, 1, 1, CURRENT_TIMESTAMP)"
    )
    connection.commit()
    connection.close()

    app = create_app(
        {
            "TESTING": True,
            "LIVE_PREDICTIONS_ENABLED": False,
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{database_path.as_posix()}",
        }
    )
    with app.app_context():
        legacy = db.session.get(ChatMessage, 1)
        assert legacy is not None and legacy.body == "legacy body"
        assert legacy.expires_at is None
        assert db.session.get(ChatMessageCreation, 1).message_id == 1
        message, created = chat_service.send_message(
            sender_id=1,
            recipient_id=1,
            body="new self message",
            client_token=str(uuid4()),
        )
        assert created is True
        assert message.sender_id == message.recipient_id == 1
        self_conversation = ChatConversation.query.filter_by(
            participant_one_id=1, participant_two_id=1
        ).one()
        assert self_conversation.temporary_mode is False
