"""Bridge forum activity into the application's notification delivery layer."""

from __future__ import annotations

from .. import db
from ..forum_models import (
    ForumComment,
    ForumCommentDislike,
    ForumCommentLike,
    ForumPost,
    ForumPostDislike,
    ForumPostLike,
)
from ..models import NotificationEvent, User
from . import notification_service


POST_COMMENT_KIND = notification_service.FORUM_POST_COMMENT_EVENT
COMMENT_REPLY_KIND = notification_service.FORUM_COMMENT_REPLY_EVENT
POST_LIKE_KIND = "forum_post_like"
POST_DISLIKE_KIND = "forum_post_dislike"
COMMENT_LIKE_KIND = "forum_comment_like"
COMMENT_DISLIKE_KIND = "forum_comment_dislike"
REACTION_EVENT_KINDS = frozenset(
    {
        POST_LIKE_KIND,
        POST_DISLIKE_KIND,
        COMMENT_LIKE_KIND,
        COMMENT_DISLIKE_KIND,
    }
)


def record_comment_notification(
    post: ForumPost,
    comment: ForumComment,
    actor: User,
) -> NotificationEvent | None:
    """Record the one forum notification implied by a new comment.

    A direct post comment targets only the post author.  A reply targets only
    the author of its immediate parent comment.  This intentionally does not
    notify the post author about replies elsewhere in the thread, and it never
    sends a user a notification about their own action.

    Args:
        post: Discussion receiving the new comment.
        comment: Newly flushed direct comment or reply.
        actor: Authenticated user who created ``comment``.

    Returns:
        The shared durable notification event, or ``None`` when the action is
        a self-notification or its intended recipient deleted their account.
    """
    if comment.id is None:
        raise ValueError("The comment must be flushed before notification creation.")
    if comment.created_at is None:
        raise ValueError(
            "The comment timestamp must exist before notification creation."
        )

    if comment.parent_comment_id is None:
        recipient_user_id = post.author_id
        kind = POST_COMMENT_KIND
        title = "תגובה חדשה בדיון שלך"
        message = f"{actor.username} הגיב/ה לדיון: {post.subject}"
    else:
        parent = comment.parent
        if parent is None:
            parent = db.session.get(ForumComment, comment.parent_comment_id)
        if parent is None or parent.post_id != post.id:
            raise ValueError("A reply must reference a comment in the same discussion.")
        recipient_user_id = parent.author_id
        kind = COMMENT_REPLY_KIND
        title = "תגובה חדשה לתגובה שלך"
        message = f"{actor.username} הגיב/ה לתגובה שלך בדיון: {post.subject}"

    if recipient_user_id is None or recipient_user_id == actor.id:
        return None

    channel = (
        notification_service.WEB_PUSH_CHANNEL
        if notification_service.user_has_active_push_subscription(recipient_user_id)
        else notification_service.EMAIL_CHANNEL
    )
    return notification_service.queue_notification_event(
        user_id=recipient_user_id,
        event_type=kind,
        idempotency_key=(
            f"forum:{kind}:{comment.id}:{recipient_user_id}:"
            f"{comment.created_at.isoformat(timespec='microseconds')}"
        ),
        title=title,
        body=message,
        target_url=f"/forum/posts/{post.id}#comment-{comment.id}",
        channels=(channel,),
        source_type="forum_comment",
        source_id=str(comment.id),
        payload={
            "actor_user_id": actor.id,
            "post_id": post.id,
            "comment_id": comment.id,
            "parent_comment_id": comment.parent_comment_id,
            "comment_created_at": comment.created_at.isoformat(),
        },
        fallback_email_when_push_unavailable=True,
        commit=False,
    )


def record_reaction_notification(
    target: ForumPost | ForumComment,
    reaction: ForumPostLike | ForumPostDislike | ForumCommentLike | ForumCommentDislike,
    actor: User,
) -> NotificationEvent | None:
    """Record a durable live/Web-Push event for one newly added reaction.

    Removing a reaction never calls this function.  A self-reaction and a
    reaction on content whose author has deleted their account create no
    event.  The caller flushes the reaction first and commits it together with
    this event, so a notification can never describe a reaction that rolled
    back.

    :param target: Post or comment receiving the new reaction.
    :param reaction: Newly flushed like or dislike row for ``target``.
    :param actor: Authenticated account adding the reaction.
    :return: The queued event, or ``None`` when no recipient exists.
    :raises ValueError: If target/reaction types do not match or the reaction
        has not been flushed.
    """
    if reaction.id is None or reaction.created_at is None:
        raise ValueError("The reaction must be flushed before notification creation.")

    if isinstance(target, ForumPost):
        recipient_user_id = target.author_id
        target_url = f"/forum/posts/{target.id}"
        source_type = "forum_post_reaction"
        if isinstance(reaction, ForumPostLike):
            event_type = POST_LIKE_KIND
            reaction_label = "לייק"
            reaction_value = "like"
        elif isinstance(reaction, ForumPostDislike):
            event_type = POST_DISLIKE_KIND
            reaction_label = "דיסלייק"
            reaction_value = "dislike"
        else:
            raise ValueError("A post requires a post reaction row.")
        subject = target.subject
    elif isinstance(target, ForumComment):
        recipient_user_id = target.author_id
        target_url = f"/forum/posts/{target.post_id}#comment-{target.id}"
        source_type = "forum_comment_reaction"
        if isinstance(reaction, ForumCommentLike):
            event_type = COMMENT_LIKE_KIND
            reaction_label = "לייק"
            reaction_value = "like"
        elif isinstance(reaction, ForumCommentDislike):
            event_type = COMMENT_DISLIKE_KIND
            reaction_label = "דיסלייק"
            reaction_value = "dislike"
        else:
            raise ValueError("A comment requires a comment reaction row.")
        subject = target.post.subject
    else:
        raise ValueError("The reaction target must be a forum post or comment.")

    if recipient_user_id is None or recipient_user_id == actor.id:
        return None

    return notification_service.queue_notification_event(
        user_id=recipient_user_id,
        event_type=event_type,
        idempotency_key=(
            f"forum:{event_type}:{reaction.id}:{recipient_user_id}:"
            f"{reaction.created_at.isoformat(timespec='microseconds')}"
        ),
        title=f"{reaction_label} חדש בפורום",
        body=f"{actor.username} סימן/ה {reaction_label} בתוכן שלך: {subject}",
        target_url=target_url,
        channels=(notification_service.WEB_PUSH_CHANNEL,),
        source_type=source_type,
        source_id=str(reaction.id),
        payload={
            "actor_user_id": actor.id,
            "actor_username": actor.username,
            "reaction": reaction_value,
            "post_id": target.id if isinstance(target, ForumPost) else target.post_id,
            "comment_id": target.id if isinstance(target, ForumComment) else None,
        },
        fallback_email_when_push_unavailable=False,
        commit=False,
    )
