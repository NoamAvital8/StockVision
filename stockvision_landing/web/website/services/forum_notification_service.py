"""Bridge forum activity into the application's notification delivery layer."""

from __future__ import annotations

from .. import db
from ..forum_models import ForumComment, ForumPost
from ..models import NotificationEvent, User
from . import notification_service


POST_COMMENT_KIND = notification_service.FORUM_POST_COMMENT_EVENT
COMMENT_REPLY_KIND = notification_service.FORUM_COMMENT_REPLY_EVENT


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
