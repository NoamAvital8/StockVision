"""Discussion forum blueprint with threaded comments and toggled likes."""

from __future__ import annotations

import io
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from flask import (
    Blueprint,
    Response,
    abort,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    send_from_directory,
    url_for,
)
from flask_login import current_user, login_required
from PIL import Image, UnidentifiedImageError
from sqlalchemy.exc import IntegrityError, OperationalError, SQLAlchemyError
from werkzeug.datastructures import FileStorage
from werkzeug.utils import secure_filename

from . import db, limiter
from .forum_models import (
    ForumComment,
    ForumCommentDislike,
    ForumCommentLike,
    ForumPost,
    ForumPostDislike,
    ForumPostLike,
)
from .services import forum_notification_service


forum = Blueprint("forum", __name__, url_prefix="/forum")

POSTS_PER_PAGE = 30
MAX_SUBJECT_LENGTH = 160
MAX_POST_BODY_LENGTH = 10_000
MAX_COMMENT_BODY_LENGTH = 5_000
ALLOWED_IMAGE_EXTENSIONS = {"png", "jpg", "jpeg", "gif", "webp"}
IMAGE_FORMAT_EXTENSIONS = {
    "PNG": {"png"},
    "JPEG": {"jpg", "jpeg"},
    "GIF": {"gif"},
    "WEBP": {"webp"},
}
IMAGE_EXTENSION_MIMETYPES = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "gif": "image/gif",
    "webp": "image/webp",
}
STORED_IMAGE_NAME_PATTERN = re.compile(
    r"^[0-9a-f]{32}\.(?:png|jpg|jpeg|gif|webp)$"
)
# Any genuine photo is far under this; a header claiming more pixels than
# this is treated as a decompression-bomb attempt regardless of file size.
MAX_FORUM_IMAGE_PIXELS = 40_000_000


class ForumValidationError(ValueError):
    """Signal that user-supplied forum content is invalid."""


class ForumImageError(ForumValidationError):
    """Signal that an uploaded forum image failed validation.
    Carries the HTTP status code the route should respond with, since
    different failures (unsupported type, oversized file, corrupt or
    bomb-like image data) map to different, more specific status codes than
    a plain validation error.
    """

    def __init__(self, message: str, *, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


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


def _store_forum_image(file_storage: FileStorage | None) -> str | None:
    """Validate an optional post image and persist it under the forum
    upload directory. Rejects a disguised non-image file, a genuine image
    whose encoded format does not match its extension, an oversized upload,
    and an image whose declared pixel dimensions are large enough to be a
    decompression-bomb attempt, without ever fully decoding attacker-controlled
    pixel data into memory. Filesystem failures become a defined HTTP 503
    response instead of leaking an internal server error.
    :param file_storage: The image multipart field from the post form, or
        an empty field when the author did not attach a file.
    :return: The randomly generated stored filename, or None when no file
        was supplied.
    :raises ForumImageError: If the extension is not an allowed image type
        (415), the file exceeds the configured size limit (413), or the
        extension does not match the encoded image (415), the bytes do not
        decode as a genuine, safely sized image (422), or the upload storage
        is unavailable (503).
    """
    if file_storage is None:
        return None

    original_filename = file_storage.filename
    if original_filename is None or original_filename == "":
        return None
    if not isinstance(original_filename, str):
        raise ForumImageError(
            "שם הקובץ שהועלה אינו תקין.",
            status_code=400,
        )

    safe_name = secure_filename(original_filename)
    extension = safe_name.rsplit(".", 1)[-1].lower() if "." in safe_name else ""
    if extension not in ALLOWED_IMAGE_EXTENSIONS:
        raise ForumImageError(
            "סוג הקובץ אינו נתמך. ניתן להעלות PNG, JPG, GIF או WEBP בלבד.",
            status_code=415,
        )

    max_bytes = current_app.config["FORUM_IMAGE_MAX_BYTES"]
    raw_bytes = file_storage.stream.read(max_bytes + 1)
    if not raw_bytes:
        raise ForumImageError("הקובץ שהועלה ריק.", status_code=400)
    if len(raw_bytes) > max_bytes:
        raise ForumImageError(
            f"הקובץ גדול מדי. הגודל המרבי המותר הוא {max_bytes // (1024 * 1024)}MB.",
            status_code=413,
        )

    try:
        with Image.open(io.BytesIO(raw_bytes)) as image:
            width, height = image.size
            if width * height > MAX_FORUM_IMAGE_PIXELS:
                raise ForumImageError(
                    "רזולוציית התמונה חריגה מדי.",
                    status_code=422,
                )
            detected_format = str(image.format or "").upper()
            detected_extensions = IMAGE_FORMAT_EXTENSIONS.get(
                detected_format,
                set(),
            )
            if extension not in detected_extensions:
                raise ForumImageError(
                    "סיומת הקובץ אינה תואמת לסוג התמונה בפועל.",
                    status_code=415,
                )
            image.verify()
    except ForumImageError:
        raise
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError) as exc:
        raise ForumImageError(
            "הקובץ אינו תמונה תקינה.",
            status_code=422,
        ) from exc

    stored_name = f"{uuid.uuid4().hex}.{extension}"
    upload_dir = Path(current_app.config["FORUM_UPLOAD_DIR"])
    destination = upload_dir / stored_name
    try:
        destination.write_bytes(raw_bytes)
    except OSError as exc:
        try:
            destination.unlink(missing_ok=True)
        except OSError:
            pass
        current_app.logger.exception("Forum upload storage is unavailable.")
        raise ForumImageError(
            "לא ניתן לשמור את התמונה כרגע. נסו שוב מאוחר יותר.",
            status_code=503,
        ) from exc
    return stored_name


def _remove_stored_forum_image(filename: object | None) -> None:
    """Remove one application-generated forum image when its post is gone.

    The database value is treated as untrusted even though normal uploads use
    random names. Only the exact generated-name format is eligible for
    deletion, preventing a corrupted row from turning cleanup into an
    arbitrary file-delete operation. Cleanup failures are logged because the
    database mutation has already succeeded and must not be reported as a
    failed user action.

    :param filename: Stored image filename from a forum post, or ``None`` for
        a text-only post.
    :return: Nothing.
    """
    if not isinstance(filename, str) or not STORED_IMAGE_NAME_PATTERN.fullmatch(
        filename
    ):
        return

    image_path = Path(current_app.config["FORUM_UPLOAD_DIR"]) / filename
    try:
        image_path.unlink(missing_ok=True)
    except OSError:
        current_app.logger.exception(
            "Could not remove orphaned forum image %s.",
            filename,
        )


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
    disliked_post = False
    liked_comment_ids: set[int] = set()
    disliked_comment_ids: set[int] = set()
    if current_user.is_authenticated:
        liked_post = (
            db.session.get(ForumPostLike, (current_user.id, post.id)) is not None
        )
        disliked_post = (
            db.session.get(ForumPostDislike, (current_user.id, post.id)) is not None
        )
        comment_ids = [comment.id for comment in comments]
        liked_comment_ids = {
            row.comment_id
            for row in ForumCommentLike.query.filter(
                ForumCommentLike.user_id == current_user.id,
                ForumCommentLike.comment_id.in_(comment_ids),
            ).all()
        }
        disliked_comment_ids = {
            row.comment_id
            for row in ForumCommentDislike.query.filter(
                ForumCommentDislike.user_id == current_user.id,
                ForumCommentDislike.comment_id.in_(comment_ids),
            ).all()
        }

    rendered = render_template(
        "forum/post_detail.html",
        active_page="forum",
        post=post,
        comment_tree=_comment_tree(comments),
        comment_count=len(comments),
        liked_post=liked_post,
        disliked_post=disliked_post,
        liked_comment_ids=liked_comment_ids,
        disliked_comment_ids=disliked_comment_ids,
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
    """Validate and persist one authenticated user's discussion.

    If persistence fails after an image was written, the image is removed so
    rejected posts cannot consume upload storage indefinitely.

    :return: A redirect to the new discussion, a rendered validation response,
        or HTTP 503 when the database cannot persist the post.
    """
    raw_subject = request.form.get("subject", "")
    raw_body = request.form.get("body", "")
    try:
        subject = _normalized_subject(raw_subject)
        body = _normalized_body(raw_body, maximum_length=MAX_POST_BODY_LENGTH)
        image_filename = _store_forum_image(request.files.get("image"))
    except ForumValidationError as exc:
        flash(str(exc), "error")
        return _render_index(
            status_code=getattr(exc, "status_code", 400),
            draft_subject=raw_subject.strip(),
            draft_body=raw_body.strip(),
        )

    post = ForumPost(
        author_id=current_user.id,
        subject=subject,
        body=body,
        image_filename=image_filename,
    )
    db.session.add(post)
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        _remove_stored_forum_image(image_filename)
        abort(503, description="The discussion could not be saved.")
    flash("הדיון פורסם בהצלחה.", "success")
    return redirect(url_for("forum.post_detail", post_id=post.id))


@forum.get("/uploads/<path:filename>")
@limiter.limit("240 per minute")
def uploaded_image(filename: str) -> Response:
    """Serve one previously validated and stored forum post image.
    send_from_directory rejects any path-traversal attempt in filename
    before this view runs, and only stored, randomly generated names live
    in the upload directory in the first place.
    :param filename: Stored filename produced by _store_forum_image.
    :return: The stored image file with an explicit supported image MIME type,
        served read-only from the forum upload directory.
    """
    upload_dir = current_app.config["FORUM_UPLOAD_DIR"]
    extension = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    mimetype = IMAGE_EXTENSION_MIMETYPES.get(extension)
    if mimetype is None:
        abort(404)
    return send_from_directory(upload_dir, filename, mimetype=mimetype)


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
@limiter.limit("30 per minute")
def toggle_post_like(post_id: int) -> Response:
    """Toggle the authenticated user's unique like on one discussion.
    Adding a like clears any existing dislike from the same user on the
    same post first, so a user can never hold both at once.
    """
    post = _post_or_404(post_id)
    identity = (current_user.id, post.id)
    like = db.session.get(ForumPostLike, identity)
    if like is None:
        opposite = db.session.get(ForumPostDislike, identity)
        if opposite is not None:
            db.session.delete(opposite)
        db.session.add(ForumPostLike(user_id=current_user.id, post_id=post.id))
    else:
        db.session.delete(like)
    try:
        db.session.commit()
    except (IntegrityError, OperationalError):
        # A concurrent request for the same (user, target) pair can insert
        # first: PostgreSQL raises IntegrityError on the duplicate primary
        # key; SQLite's coarser locking can instead raise OperationalError
        # ("database is locked") under real contention. Either way, someone
        # else's request already resolved this toggle, so this one is a
        # safe no-op rather than an unhandled 500.
        db.session.rollback()
    return redirect(url_for("forum.post_detail", post_id=post.id))


@forum.post("/posts/<int:post_id>/dislike")
@login_required
@limiter.limit("30 per minute")
def toggle_post_dislike(post_id: int) -> Response:
    """Toggle the authenticated user's unique dislike on one discussion.
    Adding a dislike clears any existing like the same way toggle_post_like
    clears a dislike, so the two stay mutually exclusive either direction.
    """
    post = _post_or_404(post_id)
    identity = (current_user.id, post.id)
    dislike = db.session.get(ForumPostDislike, identity)
    if dislike is None:
        opposite = db.session.get(ForumPostLike, identity)
        if opposite is not None:
            db.session.delete(opposite)
        db.session.add(ForumPostDislike(user_id=current_user.id, post_id=post.id))
    else:
        db.session.delete(dislike)
    try:
        db.session.commit()
    except (IntegrityError, OperationalError):
        db.session.rollback()
    return redirect(url_for("forum.post_detail", post_id=post.id))


@forum.post("/comments/<int:comment_id>/like")
@login_required
@limiter.limit("30 per minute")
def toggle_comment_like(comment_id: int) -> Response:
    """Toggle the authenticated user's unique like on one forum comment.
    Adding a like clears any existing dislike the same way toggle_post_like
    does for posts.
    """
    comment = _comment_or_404(comment_id)
    identity = (current_user.id, comment.id)
    like = db.session.get(ForumCommentLike, identity)
    if like is None:
        opposite = db.session.get(ForumCommentDislike, identity)
        if opposite is not None:
            db.session.delete(opposite)
        db.session.add(
            ForumCommentLike(user_id=current_user.id, comment_id=comment.id)
        )
    else:
        db.session.delete(like)
    try:
        db.session.commit()
    except (IntegrityError, OperationalError):
        # A concurrent request for the same (user, target) pair can insert
        # first: PostgreSQL raises IntegrityError on the duplicate primary
        # key; SQLite's coarser locking can instead raise OperationalError
        # ("database is locked") under real contention. Either way, someone
        # else's request already resolved this toggle, so this one is a
        # safe no-op rather than an unhandled 500.
        db.session.rollback()
    return redirect(
        url_for(
            "forum.post_detail",
            post_id=comment.post_id,
            _anchor=f"comment-{comment.id}",
        )
    )


@forum.post("/comments/<int:comment_id>/dislike")
@login_required
@limiter.limit("30 per minute")
def toggle_comment_dislike(comment_id: int) -> Response:
    """Toggle the authenticated user's unique dislike on one forum comment.
    Adding a dislike clears any existing like the same way
    toggle_comment_like clears a dislike.
    """
    comment = _comment_or_404(comment_id)
    identity = (current_user.id, comment.id)
    dislike = db.session.get(ForumCommentDislike, identity)
    if dislike is None:
        opposite = db.session.get(ForumCommentLike, identity)
        if opposite is not None:
            db.session.delete(opposite)
        db.session.add(
            ForumCommentDislike(user_id=current_user.id, comment_id=comment.id)
        )
    else:
        db.session.delete(dislike)
    try:
        db.session.commit()
    except (IntegrityError, OperationalError):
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
    """Delete an author's discussion and its stored image.

    The database deletion is committed before best-effort file cleanup so a
    filesystem problem cannot leave a deleted discussion visible. Database
    failures are rolled back and returned as a defined HTTP 503 response.

    :param post_id: Integer identifier of the discussion to delete.
    :return: A redirect to the forum index after successful deletion.
    """
    post = _post_or_404(post_id)
    if post.author_id != current_user.id:
        abort(403)
    image_filename = post.image_filename
    db.session.delete(post)
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        abort(503, description="The discussion could not be deleted.")
    _remove_stored_forum_image(image_filename)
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
