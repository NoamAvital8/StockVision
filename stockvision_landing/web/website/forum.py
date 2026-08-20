"""Discussion forum blueprint with threaded comments and toggled likes."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from flask import (
    Blueprint,
    Response,
    abort,
    flash,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_login import current_user, login_required
from sqlalchemy.exc import IntegrityError

from . import db, limiter
from .forum_models import (
    ForumComment,
    ForumCommentLike,
    ForumPost,
    ForumPostLike,
)
from .services import forum_notification_service


forum = Blueprint("forum", __name__, url_prefix="/forum")

POSTS_PER_PAGE = 30
MAX_SUBJECT_LENGTH = 160
MAX_POST_BODY_LENGTH = 10_000
MAX_COMMENT_BODY_LENGTH = 5_000


class ForumValidationError(ValueError):
    """Signal that user-supplied forum content is invalid."""


@dataclass(slots=True)
class CommentNode:
    """Presentation-only node used to render an arbitrary reply tree."""

    comment: ForumComment
    children: list["CommentNode"] = field(default_factory=list)


def _normalized_subject(raw_subject: str) -> str:
    """Validate and normalize one discussion subject."""
    subject = re.sub(r"\s+", " ", raw_subject).strip()
    if len(subject) < 3:
        raise ForumValidationError("נושא הדיון חייב להכיל לפחות 3 תווים.")
    if len(subject) > MAX_SUBJECT_LENGTH:
        raise ForumValidationError("נושא הדיון ארוך מדי.")
    return subject


def _normalized_body(raw_body: str, *, maximum_length: int) -> str:
    """Validate forum text while preserving intentional line breaks."""
    body = raw_body.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not body:
        raise ForumValidationError("יש להזין תוכן.")
    if len(body) > maximum_length:
        raise ForumValidationError("התוכן ארוך מדי.")
    return body


def _requested_page() -> int:
    """Return a validated one-based forum page number."""
    raw_page = request.args.get("page", "1").strip()
    try:
        page = int(raw_page)
    except ValueError:
        abort(400, description="Forum page must be a positive integer.")
    if page < 1:
        abort(400, description="Forum page must be a positive integer.")
    return page


def _forum_posts_page(page: int) -> tuple[list[ForumPost], bool]:
    """Load one bounded page and whether another page follows it."""
    rows = (
        ForumPost.query.order_by(ForumPost.created_at.desc(), ForumPost.id.desc())
        .offset((page - 1) * POSTS_PER_PAGE)
        .limit(POSTS_PER_PAGE + 1)
        .all()
    )
    return rows[:POSTS_PER_PAGE], len(rows) > POSTS_PER_PAGE


def _render_index(
    *,
    status_code: int = 200,
    draft_subject: str = "",
    draft_body: str = "",
) -> str | tuple[str, int]:
    """Render the discussion list and optional rejected form values."""
    page = _requested_page()
    posts, has_next = _forum_posts_page(page)
    rendered = render_template(
        "forum/index.html",
        active_page="forum",
        posts=posts,
        page=page,
        has_next=has_next,
        draft_subject=draft_subject,
        draft_body=draft_body,
        max_subject_length=MAX_SUBJECT_LENGTH,
        max_post_body_length=MAX_POST_BODY_LENGTH,
    )
    if status_code == 200:
        return rendered
    return rendered, status_code


def _post_or_404(post_id: int) -> ForumPost:
    """Load a discussion or terminate the request with HTTP 404."""
    post = db.session.get(ForumPost, post_id)
    if post is None:
        abort(404)
    return post


def _comment_or_404(comment_id: int) -> ForumComment:
    """Load a forum comment or terminate the request with HTTP 404."""
    comment = db.session.get(ForumComment, comment_id)
    if comment is None:
        abort(404)
    return comment


def _comment_tree(comments: list[ForumComment]) -> list[CommentNode]:
    """Build a deterministic tree without recursive database queries."""
    nodes = {comment.id: CommentNode(comment) for comment in comments}
    roots: list[CommentNode] = []
    for comment in comments:
        node = nodes[comment.id]
        parent = nodes.get(comment.parent_comment_id)
        if parent is None or parent is node:
            roots.append(node)
        else:
            parent.children.append(node)
    return roots


def _render_post(
    post: ForumPost,
    *,
    status_code: int = 200,
    draft_comment: str = "",
    draft_parent_id: int | None = None,
) -> str | tuple[str, int]:
    """Render one discussion, its reply tree, and viewer-specific like state."""
    comments = (
        ForumComment.query.filter_by(post_id=post.id)
        .order_by(ForumComment.created_at.asc(), ForumComment.id.asc())
        .all()
    )
    liked_post = False
    liked_comment_ids: set[int] = set()
    if current_user.is_authenticated:
        liked_post = (
            db.session.get(ForumPostLike, (current_user.id, post.id)) is not None
        )
        liked_comment_ids = {
            row.comment_id
            for row in ForumCommentLike.query.filter(
                ForumCommentLike.user_id == current_user.id,
                ForumCommentLike.comment_id.in_([comment.id for comment in comments]),
            ).all()
        }

    rendered = render_template(
        "forum/post_detail.html",
        active_page="forum",
        post=post,
        comment_tree=_comment_tree(comments),
        comment_count=len(comments),
        liked_post=liked_post,
        liked_comment_ids=liked_comment_ids,
        draft_comment=draft_comment,
        draft_parent_id=draft_parent_id,
        max_comment_body_length=MAX_COMMENT_BODY_LENGTH,
    )
    if status_code == 200:
        return rendered
    return rendered, status_code


@forum.get("/")
@limiter.limit("120 per minute")
def index() -> str | tuple[str, int]:
    """Show newest forum discussions and a creation form for signed-in users."""
    return _render_index()


@forum.post("/posts")
@login_required
@limiter.limit("6 per hour")
def create_post() -> Response | tuple[str, int]:
    """Validate and persist one authenticated user's discussion."""
    raw_subject = request.form.get("subject", "")
    raw_body = request.form.get("body", "")
    try:
        subject = _normalized_subject(raw_subject)
        body = _normalized_body(raw_body, maximum_length=MAX_POST_BODY_LENGTH)
    except ForumValidationError as exc:
        flash(str(exc), "error")
        return _render_index(
            status_code=400,
            draft_subject=raw_subject.strip(),
            draft_body=raw_body.strip(),
        )

    post = ForumPost(author_id=current_user.id, subject=subject, body=body)
    db.session.add(post)
    db.session.commit()
    flash("הדיון פורסם בהצלחה.", "success")
    return redirect(url_for("forum.post_detail", post_id=post.id))


@forum.get("/posts/<int:post_id>")
@limiter.limit("120 per minute")
def post_detail(post_id: int) -> str | tuple[str, int]:
    """Show one discussion and its complete threaded comment tree."""
    return _render_post(_post_or_404(post_id))


@forum.post("/posts/<int:post_id>/comments")
@login_required
@limiter.limit("30 per hour")
def create_comment(post_id: int) -> Response | tuple[str, int]:
    """Create a direct post comment or reply and its single notification."""
    post = _post_or_404(post_id)
    raw_body = request.form.get("body", "")
    raw_parent_id = request.form.get("parent_comment_id", "").strip()
    parent: ForumComment | None = None
    if raw_parent_id:
        try:
            parent_id = int(raw_parent_id)
        except ValueError:
            flash("התגובה שאליה ניסית להגיב אינה תקינה.", "error")
            return _render_post(
                post,
                status_code=400,
                draft_comment=raw_body.strip(),
            )
        parent = db.session.get(ForumComment, parent_id)
        if parent is None or parent.post_id != post.id:
            flash("ניתן להגיב רק לתגובה מתוך הדיון הנוכחי.", "error")
            return _render_post(
                post,
                status_code=400,
                draft_comment=raw_body.strip(),
            )

    try:
        body = _normalized_body(raw_body, maximum_length=MAX_COMMENT_BODY_LENGTH)
    except ForumValidationError as exc:
        flash(str(exc), "error")
        return _render_post(
            post,
            status_code=400,
            draft_comment=raw_body.strip(),
            draft_parent_id=parent.id if parent is not None else None,
        )

    comment = ForumComment(
        post_id=post.id,
        author_id=current_user.id,
        parent_comment_id=parent.id if parent is not None else None,
        body=body,
    )
    db.session.add(comment)
    db.session.flush()
    forum_notification_service.record_comment_notification(
        post,
        comment,
        current_user,
    )
    db.session.commit()
    flash("התגובה פורסמה בהצלחה.", "success")
    return redirect(
        url_for("forum.post_detail", post_id=post.id, _anchor=f"comment-{comment.id}")
    )


@forum.post("/posts/<int:post_id>/like")
@login_required
@limiter.limit("120 per minute")
def toggle_post_like(post_id: int) -> Response:
    """Toggle the authenticated user's unique like on one discussion."""
    post = _post_or_404(post_id)
    identity = (current_user.id, post.id)
    like = db.session.get(ForumPostLike, identity)
    if like is None:
        db.session.add(ForumPostLike(user_id=current_user.id, post_id=post.id))
    else:
        db.session.delete(like)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
    return redirect(url_for("forum.post_detail", post_id=post.id))


@forum.post("/comments/<int:comment_id>/like")
@login_required
@limiter.limit("120 per minute")
def toggle_comment_like(comment_id: int) -> Response:
    """Toggle the authenticated user's unique like on one forum comment."""
    comment = _comment_or_404(comment_id)
    identity = (current_user.id, comment.id)
    like = db.session.get(ForumCommentLike, identity)
    if like is None:
        db.session.add(
            ForumCommentLike(user_id=current_user.id, comment_id=comment.id)
        )
    else:
        db.session.delete(like)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
    return redirect(
        url_for(
            "forum.post_detail",
            post_id=comment.post_id,
            _anchor=f"comment-{comment.id}",
        )
    )


@forum.post("/posts/<int:post_id>/delete")
@login_required
@limiter.limit("20 per hour")
def delete_post(post_id: int) -> Response:
    """Delete a discussion only when requested by its author."""
    post = _post_or_404(post_id)
    if post.author_id != current_user.id:
        abort(403)
    db.session.delete(post)
    db.session.commit()
    flash("הדיון נמחק.", "success")
    return redirect(url_for("forum.index"))


@forum.post("/comments/<int:comment_id>/delete")
@login_required
@limiter.limit("20 per hour")
def delete_comment(comment_id: int) -> Response:
    """Delete an author's leaf comment without deleting other users' replies."""
    comment = _comment_or_404(comment_id)
    if comment.author_id != current_user.id:
        abort(403)
    if ForumComment.query.filter_by(parent_comment_id=comment.id).first() is not None:
        abort(409, description="A comment with replies cannot be deleted.")
    post_id = comment.post_id
    db.session.delete(comment)
    db.session.commit()
    flash("התגובה נמחקה.", "success")
    return redirect(url_for("forum.post_detail", post_id=post_id))
