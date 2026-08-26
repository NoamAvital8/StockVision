"""Persistent forum discussions, threaded comments, and likes.

The forum models live outside :mod:`website.models` so the feature can be
integrated without expanding that already busy module.  Importing the forum
blueprint imports this module before ``db.create_all()`` and therefore
registers every table with the shared SQLAlchemy metadata.
"""

from __future__ import annotations

from . import db
from .models import utc_now


class ForumPost(db.Model):
    """Store one discussion, retaining it after its author deletes an account."""

    __tablename__ = "forum_post"
    __table_args__ = (
        db.CheckConstraint(
            "length(trim(subject)) BETWEEN 3 AND 160",
            name="ck_forum_post_subject_length",
        ),
        db.CheckConstraint(
            "length(trim(body)) BETWEEN 1 AND 10000",
            name="ck_forum_post_body_length",
        ),
        db.CheckConstraint(
            "image_filename IS NULL OR video_filename IS NULL",
            name="ck_forum_post_single_media",
        ),
    )

    id = db.Column(db.Integer, primary_key=True)
    author_id = db.Column(
        db.Integer,
        db.ForeignKey("user.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    subject = db.Column(db.String(160), nullable=False)
    body = db.Column(db.Text, nullable=False)
    image_filename = db.Column(db.String(80), nullable=True, index=True)
    video_filename = db.Column(db.String(80), nullable=True, index=True)
    created_at = db.Column(db.DateTime, default=utc_now, nullable=False, index=True)
    updated_at = db.Column(
        db.DateTime,
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )

    author = db.relationship("User", foreign_keys=[author_id], lazy="joined")
    comments = db.relationship(
        "ForumComment",
        back_populates="post",
        cascade="all, delete-orphan",
        passive_deletes=True,
        lazy="selectin",
        order_by="ForumComment.created_at.asc()",
    )
    likes = db.relationship(
        "ForumPostLike",
        back_populates="post",
        cascade="all, delete-orphan",
        passive_deletes=True,
        lazy="selectin",
    )
    dislikes = db.relationship(
        "ForumPostDislike",
        back_populates="post",
        cascade="all, delete-orphan",
        passive_deletes=True,
        lazy="selectin",
    )


class ForumComment(db.Model):
    """Store a comment or reply, including optional validated media.

    Comment ownership is deliberately nullable so public discussion history
    survives account deletion.  As with a discussion post, one comment may
    reference either an image or a video, never both.
    """

    __tablename__ = "forum_comment"
    __table_args__ = (
        db.CheckConstraint(
            "length(trim(body)) BETWEEN 1 AND 5000",
            name="ck_forum_comment_body_length",
        ),
        db.CheckConstraint(
            "parent_comment_id IS NULL OR parent_comment_id <> id",
            name="ck_forum_comment_not_own_parent",
        ),
        db.CheckConstraint(
            "image_filename IS NULL OR video_filename IS NULL",
            name="ck_forum_comment_single_media",
        ),
        db.Index(
            "ix_forum_comment_post_parent_created",
            "post_id",
            "parent_comment_id",
            "created_at",
        ),
    )

    id = db.Column(db.Integer, primary_key=True)
    post_id = db.Column(
        db.Integer,
        db.ForeignKey("forum_post.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    author_id = db.Column(
        db.Integer,
        db.ForeignKey("user.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    parent_comment_id = db.Column(
        db.Integer,
        db.ForeignKey("forum_comment.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    body = db.Column(db.Text, nullable=False)
    image_filename = db.Column(db.String(80), nullable=True, index=True)
    video_filename = db.Column(db.String(80), nullable=True, index=True)
    created_at = db.Column(db.DateTime, default=utc_now, nullable=False, index=True)
    updated_at = db.Column(
        db.DateTime,
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )

    post = db.relationship("ForumPost", back_populates="comments")
    author = db.relationship("User", foreign_keys=[author_id], lazy="joined")
    parent = db.relationship(
        "ForumComment",
        back_populates="replies",
        foreign_keys=[parent_comment_id],
        remote_side=[id],
    )
    replies = db.relationship(
        "ForumComment",
        back_populates="parent",
        passive_deletes=True,
        lazy="selectin",
        order_by="ForumComment.created_at.asc()",
    )
    likes = db.relationship(
        "ForumCommentLike",
        back_populates="comment",
        cascade="all, delete-orphan",
        passive_deletes=True,
        lazy="selectin",
    )
    dislikes = db.relationship(
        "ForumCommentDislike",
        back_populates="comment",
        cascade="all, delete-orphan",
        passive_deletes=True,
        lazy="selectin",
    )


class ForumDiscussionCreation(db.Model):
    """Record one successful discussion creation for rolling quota checks.

    The ledger is intentionally separate from :class:`ForumPost`. Deleting a
    post sets ``post_id`` to ``NULL`` but keeps this row, so an author cannot
    evade the ten-per-24-hours anti-spam quota by repeatedly creating and
    deleting discussions.
    """

    __tablename__ = "forum_discussion_creation"
    __table_args__ = (
        db.UniqueConstraint(
            "post_id",
            name="uq_forum_discussion_creation_post_id",
        ),
        db.Index(
            "ix_forum_discussion_creation_user_created",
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
    post_id = db.Column(
        db.Integer,
        db.ForeignKey("forum_post.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at = db.Column(db.DateTime, default=utc_now, nullable=False)


class ForumCommentCreation(db.Model):
    """Record one successful comment or reply for a discussion quota.

    Deleting an individual comment sets ``comment_id`` to ``NULL`` while the
    quota record remains. Deleting the containing discussion cascades through
    ``post_id`` and removes the now-irrelevant ledger rows.
    """

    __tablename__ = "forum_comment_creation"
    __table_args__ = (
        db.UniqueConstraint(
            "comment_id",
            name="uq_forum_comment_creation_comment_id",
        ),
        db.Index(
            "ix_forum_comment_creation_user_post",
            "user_id",
            "post_id",
        ),
    )

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer,
        db.ForeignKey("user.id", ondelete="CASCADE"),
        nullable=False,
    )
    post_id = db.Column(
        db.Integer,
        db.ForeignKey("forum_post.id", ondelete="CASCADE"),
        nullable=False,
    )
    comment_id = db.Column(
        db.Integer,
        db.ForeignKey("forum_comment.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at = db.Column(db.DateTime, default=utc_now, nullable=False)


class ForumPostLike(db.Model):
    """Represent one user's like on one discussion.

    The reaction keeps a surrogate identity so deleting its user can set
    ``user_id`` to ``NULL`` without deleting the historical count.  The
    nullable unique pair still enforces one reaction for every active user;
    SQL databases permit multiple anonymous rows after different users delete
    their accounts.
    """

    __tablename__ = "forum_post_like"
    # Simultaneous toggle requests may legitimately delete the same row after
    # both sessions observed it.  The operation is intentionally idempotent,
    # so a zero-row DELETE is an accepted concurrent outcome rather than a
    # stale-data warning.
    __mapper_args__ = {"confirm_deleted_rows": False}
    __table_args__ = (
        db.UniqueConstraint(
            "user_id",
            "post_id",
            name="uq_forum_post_like_user_post",
        ),
    )

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer,
        db.ForeignKey("user.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    post_id = db.Column(
        db.Integer,
        db.ForeignKey("forum_post.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    created_at = db.Column(db.DateTime, default=utc_now, nullable=False)

    user = db.relationship("User", foreign_keys=[user_id], lazy="joined")
    post = db.relationship("ForumPost", back_populates="likes")


class ForumCommentLike(db.Model):
    """Represent one user's retained like on one forum comment."""

    __tablename__ = "forum_comment_like"
    __mapper_args__ = {"confirm_deleted_rows": False}
    __table_args__ = (
        db.UniqueConstraint(
            "user_id",
            "comment_id",
            name="uq_forum_comment_like_user_comment",
        ),
    )

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer,
        db.ForeignKey("user.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    comment_id = db.Column(
        db.Integer,
        db.ForeignKey("forum_comment.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    created_at = db.Column(db.DateTime, default=utc_now, nullable=False)

    user = db.relationship("User", foreign_keys=[user_id], lazy="joined")
    comment = db.relationship("ForumComment", back_populates="likes")


class ForumPostDislike(db.Model):
    """Represent one user's dislike on one discussion.
    Mirrors ForumPostLike exactly: the active-user unique pair is the same
    concurrency guard proven under real simultaneous requests for likes.
    A user can never hold both a like and a dislike on the same post - the
    routes that write these rows enforce that by deleting the opposite
    reaction first, not this table alone.
    """

    __tablename__ = "forum_post_dislike"
    __mapper_args__ = {"confirm_deleted_rows": False}
    __table_args__ = (
        db.UniqueConstraint(
            "user_id",
            "post_id",
            name="uq_forum_post_dislike_user_post",
        ),
    )

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer,
        db.ForeignKey("user.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    post_id = db.Column(
        db.Integer,
        db.ForeignKey("forum_post.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    created_at = db.Column(db.DateTime, default=utc_now, nullable=False)

    user = db.relationship("User", foreign_keys=[user_id], lazy="joined")
    post = db.relationship("ForumPost", back_populates="dislikes")


class ForumCommentDislike(db.Model):
    """Represent one user's dislike on one forum comment.
    Mirrors ForumCommentLike exactly; see ForumPostDislike for the
    like/dislike mutual-exclusivity note.
    """

    __tablename__ = "forum_comment_dislike"
    __mapper_args__ = {"confirm_deleted_rows": False}
    __table_args__ = (
        db.UniqueConstraint(
            "user_id",
            "comment_id",
            name="uq_forum_comment_dislike_user_comment",
        ),
    )

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer,
        db.ForeignKey("user.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    comment_id = db.Column(
        db.Integer,
        db.ForeignKey("forum_comment.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    created_at = db.Column(db.DateTime, default=utc_now, nullable=False)

    user = db.relationship("User", foreign_keys=[user_id], lazy="joined")
    comment = db.relationship("ForumComment", back_populates="dislikes")
