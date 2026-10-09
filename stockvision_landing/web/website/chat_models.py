"""Private direct-message conversations and durable anti-spam ledgers."""

from __future__ import annotations

from . import db
from .models import utc_now


class ChatConversation(db.Model):
    """Store one private conversation between an ordered pair of users."""

    __tablename__ = "chat_conversation"
    __table_args__ = (
        db.UniqueConstraint(
            "participant_one_id",
            "participant_two_id",
            name="uq_chat_conversation_participants",
        ),
        db.CheckConstraint(
            "participant_one_id <= participant_two_id",
            name="ck_chat_conversation_ordered_participants",
        ),
        db.Index(
            "ix_chat_conversation_last_message",
            "last_message_at",
            "id",
        ),
    )

    id = db.Column(db.Integer, primary_key=True)
    participant_one_id = db.Column(
        db.Integer,
        db.ForeignKey("user.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    participant_two_id = db.Column(
        db.Integer,
        db.ForeignKey("user.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    created_at = db.Column(db.DateTime, default=utc_now, nullable=False)
    last_message_at = db.Column(
        db.DateTime,
        default=utc_now,
        nullable=False,
        index=True,
    )
    temporary_mode = db.Column(db.Boolean, default=False, nullable=False)

    participant_one = db.relationship(
        "User",
        foreign_keys=[participant_one_id],
        lazy="selectin",
    )
    participant_two = db.relationship(
        "User",
        foreign_keys=[participant_two_id],
        lazy="selectin",
    )
    messages = db.relationship(
        "ChatMessage",
        back_populates="conversation",
        cascade="all, delete-orphan",
        passive_deletes=True,
        lazy="select",
        order_by="ChatMessage.id.asc()",
    )

    def other_participant(self, user_id: int):
        """Return the other user, or ``None`` for a non-participant."""
        if user_id == self.participant_one_id:
            return self.participant_two
        if user_id == self.participant_two_id:
            return self.participant_one
        return None


class ChatMessage(db.Model):
    """Store one private message visible only to its two participants."""

    __tablename__ = "chat_message"
    __table_args__ = (
        db.CheckConstraint(
            "length(trim(body)) BETWEEN 1 AND 2000",
            name="ck_chat_message_body_length",
        ),
        db.CheckConstraint(
            "image_filename IS NULL OR video_filename IS NULL",
            name="ck_chat_message_single_media",
        ),
        db.CheckConstraint(
            "length(client_token) = 36",
            name="ck_chat_message_client_token_length",
        ),
        db.UniqueConstraint(
            "sender_id",
            "client_token",
            name="uq_chat_message_sender_client_token",
        ),
        db.Index(
            "ix_chat_message_conversation_id_id",
            "conversation_id",
            "id",
        ),
        db.Index(
            "ix_chat_message_recipient_unread",
            "recipient_id",
            "read_at",
            "id",
        ),
    )

    id = db.Column(db.Integer, primary_key=True)
    conversation_id = db.Column(
        db.Integer,
        db.ForeignKey("chat_conversation.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    sender_id = db.Column(
        db.Integer,
        db.ForeignKey("user.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    recipient_id = db.Column(
        db.Integer,
        db.ForeignKey("user.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    client_token = db.Column(db.String(36), nullable=False)
    body = db.Column(db.Text, nullable=False)
    image_filename = db.Column(db.String(80), nullable=True, index=True)
    video_filename = db.Column(db.String(80), nullable=True, index=True)
    created_at = db.Column(db.DateTime, default=utc_now, nullable=False, index=True)
    expires_at = db.Column(db.DateTime, nullable=True, index=True)
    read_at = db.Column(db.DateTime, nullable=True, index=True)

    conversation = db.relationship("ChatConversation", back_populates="messages")
    sender = db.relationship("User", foreign_keys=[sender_id], lazy="joined")
    recipient = db.relationship("User", foreign_keys=[recipient_id], lazy="joined")


class ChatMessageCreation(db.Model):
    """Retain successful sends so deletion/restart cannot evade daily quotas."""

    __tablename__ = "chat_message_creation"
    __table_args__ = (
        db.UniqueConstraint(
            "message_id",
            name="uq_chat_message_creation_message_id",
        ),
        db.Index(
            "ix_chat_message_creation_user_created",
            "user_id",
            "created_at",
        ),
    )

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer,
        db.ForeignKey("user.id", ondelete="CASCADE"),
        nullable=False,
    )
    message_id = db.Column(
        db.Integer,
        db.ForeignKey("chat_message.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at = db.Column(db.DateTime, default=utc_now, nullable=False)
