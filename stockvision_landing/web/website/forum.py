"""Discussion forum blueprint with threaded comments and toggled likes."""

from __future__ import annotations

import io
import math
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from flask import (
    Blueprint,
    Response,
    abort,
    current_app,
    flash,
    make_response,
    redirect,
    render_template,
    request,
    send_from_directory,
    url_for,
)
from flask_login import current_user, login_required
from PIL import Image, UnidentifiedImageError
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError, OperationalError, SQLAlchemyError
from sqlalchemy.orm import selectinload
from werkzeug.datastructures import FileStorage
from werkzeug.utils import secure_filename

from . import db, ip_rate_limit_key, limiter
from .forum_models import (
    ForumComment,
    ForumCommentCreation,
    ForumCommentDislike,
    ForumCommentLike,
    ForumDiscussionCreation,
    ForumPost,
    ForumPostDislike,
    ForumPostLike,
)
from .models import User, utc_now
from .services import forum_notification_service, forum_video_service


forum = Blueprint("forum", __name__, url_prefix="/forum")
forum_reaction_limit = limiter.shared_limit(
    "60 per minute",
    scope="forum-reactions",
)
forum_reaction_ip_limit = limiter.shared_limit(
    "300 per minute",
    scope="forum-reactions-by-ip",
    key_func=ip_rate_limit_key,
)

POSTS_PER_PAGE = 30
MAX_SUBJECT_LENGTH = 160
MAX_POST_BODY_LENGTH = 10_000
MAX_COMMENT_BODY_LENGTH = 5_000
MAX_DISCUSSIONS_PER_24_HOURS = 10
DISCUSSION_QUOTA_WINDOW = timedelta(hours=24)
MAX_COMMENTS_PER_USER_PER_DISCUSSION = 10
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


class ForumQuotaError(ForumValidationError):
    """Signal that an authenticated user exhausted a forum content quota.

    The creation routes map this domain error to HTTP 429 and render the
    rejected text back to the author without persisting content, quota ledger
    rows, uploads, or notification events.
    """

    status_code = 429

    def __init__(
        self,
        message: str,
        *,
        retry_after_seconds: int | None = None,
    ) -> None:
        """Create one defined quota failure.

        :param message: User-visible explanation rendered as plain text.
        :param retry_after_seconds: Whole seconds until a time-based quota may
            accept another request, or ``None`` for the lifetime-per-discussion
            comment quota, which has no time-based reset.
        :return: Nothing after initializing the exception.
        """
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds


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


def _normalized_subject(raw_subject: object) -> str:
    """Validate and normalize one discussion subject.

    :param raw_subject: Untrusted submitted subject value.
    :return: A whitespace-normalized subject safe to persist as plain text.
    :raises ForumValidationError: If the value is not text or violates the
        configured subject-length bounds.
    """
    if not isinstance(raw_subject, str):
        raise ForumValidationError("נושא הדיון חייב להיות טקסט.")
    subject = re.sub(r"\s+", " ", raw_subject).strip()
    if len(subject) < 3:
        raise ForumValidationError("נושא הדיון חייב להכיל לפחות 3 תווים.")
    if len(subject) > MAX_SUBJECT_LENGTH:
        raise ForumValidationError("נושא הדיון ארוך מדי.")
    return subject


def _normalized_body(raw_body: object, *, maximum_length: int) -> str:
    """Validate forum text while preserving intentional line breaks.

    :param raw_body: Untrusted submitted post or comment body.
    :param maximum_length: Maximum accepted number of Unicode characters.
    :return: Normalized plain text with intentional line breaks preserved.
    :raises ForumValidationError: If the value is not text, is empty, or is
        longer than ``maximum_length``.
    """
    if not isinstance(raw_body, str):
        raise ForumValidationError("תוכן הדיון חייב להיות טקסט.")
    body = raw_body.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not body:
        raise ForumValidationError("יש להזין תוכן.")
    if len(body) > maximum_length:
        raise ForumValidationError("התוכן ארוך מדי.")
    return body


def _safe_draft_text(value: object) -> str:
    """Return a stripped form draft without calling string methods on data.

    :param value: Untrusted form value that may not be a string.
    :return: Stripped text for form re-rendering, or an empty string for a
        non-text value.
    """
    return value.strip() if isinstance(value, str) else ""


def _file_was_supplied(file_storage: FileStorage | None) -> bool:
    """Return whether a multipart file field contains a filename."""
    return bool(
        file_storage is not None
        and file_storage.filename is not None
        and file_storage.filename != ""
    )


def _quota_response(
    rendered: str | tuple[str, int],
    error: ForumQuotaError,
) -> Response:
    """Build a defined quota response and optional retry guidance header.

    :param rendered: Rendered forum page, optionally paired with HTTP status.
    :param error: Quota failure whose reset information should be exposed.
    :return: HTTP response carrying ``Retry-After`` only for a time-based
        quota. The lifetime per-discussion comment cap intentionally omits it.
    """
    response = make_response(rendered)
    if error.retry_after_seconds is not None:
        response.headers["Retry-After"] = str(error.retry_after_seconds)
    return response


def _lock_forum_user(user_id: int) -> User:
    """Lock and return one forum actor for an atomic quota transaction.

    :param user_id: Authenticated user's integer database identifier.
    :return: The matching user row locked until the current transaction ends.
    :raises werkzeug.exceptions.Unauthorized: If the session references a user
        that no longer exists.
    """
    user = db.session.execute(
        db.select(User).where(User.id == user_id).with_for_update()
    ).scalar_one_or_none()
    if user is None:
        abort(401, description="The authenticated forum user no longer exists.")
    return user


def _enforce_discussion_creation_quota(
    user_id: int,
    moment: datetime,
) -> None:
    """Enforce ten successful discussion creations in a rolling 24 hours.

    The actor row is locked before counting, so concurrent requests from the
    same account cannot both claim the final slot on PostgreSQL. Expired ledger
    rows are removed in the same transaction to keep storage bounded.

    :param user_id: Authenticated discussion author's database identifier.
    :param moment: Naive UTC timestamp used for the rolling-window boundary.
    :return: Nothing when another discussion may be created.
    :raises ForumQuotaError: If ten creation ledger rows remain in the active
        24-hour window.
    """
    _lock_forum_user(user_id)
    cutoff = moment - DISCUSSION_QUOTA_WINDOW
    ForumDiscussionCreation.query.filter(
        ForumDiscussionCreation.user_id == user_id,
        ForumDiscussionCreation.created_at < cutoff,
    ).delete(synchronize_session=False)
    active_creations = ForumDiscussionCreation.query.filter(
        ForumDiscussionCreation.user_id == user_id,
        ForumDiscussionCreation.created_at >= cutoff,
    ).order_by(ForumDiscussionCreation.created_at.asc()).limit(
        MAX_DISCUSSIONS_PER_24_HOURS
    ).all()
    if len(active_creations) >= MAX_DISCUSSIONS_PER_24_HOURS:
        reset_at = active_creations[0].created_at + DISCUSSION_QUOTA_WINDOW
        retry_after_seconds = max(
            1,
            math.ceil((reset_at - moment).total_seconds()),
        )
        raise ForumQuotaError(
            "ניתן לפתוח עד 10 דיונים בכל 24 שעות.",
            retry_after_seconds=retry_after_seconds,
        )


def _enforce_comment_creation_quota(user_id: int, post_id: int) -> None:
    """Enforce ten successful comments per user in one discussion.

    Direct comments and nested replies share this durable quota. Individual
    comment deletion does not delete its ledger row and therefore cannot reset
    the allowance.

    :param user_id: Authenticated comment author's database identifier.
    :param post_id: Discussion receiving the direct comment or reply.
    :return: Nothing when the user may add another comment to the discussion.
    :raises ForumQuotaError: If the user already created ten comments or
        replies in this discussion.
    """
    _lock_forum_user(user_id)
    creation_count = ForumCommentCreation.query.filter_by(
        user_id=user_id,
        post_id=post_id,
    ).count()
    if creation_count >= MAX_COMMENTS_PER_USER_PER_DISCUSSION:
        raise ForumQuotaError(
            "ניתן לפרסם עד 10 תגובות בכל דיון."
        )


def _store_forum_image(file_storage: FileStorage | None) -> str | None:
    """Validate an optional post/comment image and persist it under the forum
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

    try:
        forum_video_service.scan_forum_media(raw_bytes)
    except forum_video_service.ForumVideoError as exc:
        raise ForumImageError(str(exc), status_code=exc.status_code) from exc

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
    """Remove one application-generated forum image when its content is gone.

    The database value is treated as untrusted even though normal uploads use
    random names. Only the exact generated-name format is eligible for
    deletion, preventing a corrupted row from turning cleanup into an
    arbitrary file-delete operation. Cleanup failures are logged because the
    database mutation has already succeeded and must not be reported as a
    failed user action.

    :param filename: Stored image filename from a post/comment, or ``None``.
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
    raw_page_value = request.args.get("page", "1")
    if not isinstance(raw_page_value, str):
        abort(400, description="Forum page must be a positive integer.")
    raw_page = raw_page_value.strip()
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
        max_video_bytes=current_app.config["FORUM_VIDEO_MAX_BYTES"],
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
    viewer_is_admin = False
    if current_user.is_authenticated:
        viewer_is_admin = current_user.is_admin
        liked_post = ForumPostLike.query.filter_by(
            user_id=current_user.id,
            post_id=post.id,
        ).first() is not None
        disliked_post = ForumPostDislike.query.filter_by(
            user_id=current_user.id,
            post_id=post.id,
        ).first() is not None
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
        viewer_is_admin=viewer_is_admin,
        draft_comment=draft_comment,
        draft_parent_id=draft_parent_id,
        max_comment_body_length=MAX_COMMENT_BODY_LENGTH,
        max_forum_image_bytes=current_app.config["FORUM_IMAGE_MAX_BYTES"],
        max_forum_video_bytes=current_app.config["FORUM_VIDEO_MAX_BYTES"],
    )
    if status_code == 200:
        return rendered
    return rendered, status_code


@forum.get("/")
@limiter.limit("120 per minute")
def index() -> str | tuple[str, int]:
    """Show newest forum discussions and a creation form for signed-in users."""
    return _render_index()


@forum.get("/personal-area")
@login_required
@limiter.limit("120 per minute")
def personal_area() -> str:
    """Show the signed-in user's forum activity and received reactions.

    Likes and dislikes include reactions received on both discussions and
    comments. Only the selected content tab is loaded, while both tab totals
    remain visible so the page stays useful for accounts with long histories.

    :return: The authenticated user's personal forum activity page.
    """
    active_tab = request.args.get("tab", "posts")
    if active_tab not in {"posts", "comments"}:
        abort(400, description="Personal-area tab must be posts or comments.")

    user_id = current_user.id
    post_query = ForumPost.query.filter_by(author_id=user_id)
    comment_query = ForumComment.query.filter_by(author_id=user_id)

    post_like_count = (
        ForumPostLike.query.join(
            ForumPost,
            ForumPostLike.post_id == ForumPost.id,
        )
        .filter(ForumPost.author_id == user_id)
        .count()
    )
    comment_like_count = (
        ForumCommentLike.query.join(
            ForumComment,
            ForumCommentLike.comment_id == ForumComment.id,
        )
        .filter(ForumComment.author_id == user_id)
        .count()
    )
    post_dislike_count = (
        ForumPostDislike.query.join(
            ForumPost,
            ForumPostDislike.post_id == ForumPost.id,
        )
        .filter(ForumPost.author_id == user_id)
        .count()
    )
    comment_dislike_count = (
        ForumCommentDislike.query.join(
            ForumComment,
            ForumCommentDislike.comment_id == ForumComment.id,
        )
        .filter(ForumComment.author_id == user_id)
        .count()
    )

    user_posts: list[ForumPost] = []
    user_comments: list[ForumComment] = []
    if active_tab == "posts":
        user_posts = post_query.order_by(
            ForumPost.created_at.desc(),
            ForumPost.id.desc(),
        ).all()
    else:
        user_comments = (
            comment_query.options(selectinload(ForumComment.post))
            .order_by(ForumComment.created_at.desc(), ForumComment.id.desc())
            .all()
        )

    return render_template(
        "forum/personal_area.html",
        active_page="personal_area",
        active_tab=active_tab,
        post_count=post_query.count(),
        comment_count=comment_query.count(),
        total_likes=post_like_count + comment_like_count,
        total_dislikes=post_dislike_count + comment_dislike_count,
        user_posts=user_posts,
        user_comments=user_comments,
    )


@forum.get(
    "/personal-area/<content_type>/<int:item_id>/<reaction_type>"
)
@login_required
@limiter.limit("120 per minute")
def personal_area_reactions(
    content_type: str,
    item_id: int,
    reaction_type: str,
) -> str:
    """Show who reacted to one item owned by the signed-in user.

    The route accepts only the four supported post/comment and like/dislike
    combinations. It deliberately resolves the target together with the
    current owner's identifier, so a valid ID belonging to another author is
    indistinguishable from a missing ID (HTTP 404). Each retained reaction is
    shown with its current username, or the exact anonymous label
    ``משתמש שנמחק`` when its account was permanently deleted.

    :param content_type: ``posts`` or ``comments``.
    :param item_id: Identifier of the owned post or comment.
    :param reaction_type: ``likes`` or ``dislikes``.
    :return: An owner-only page listing the target's current reactions.
    """
    if reaction_type not in {"likes", "dislikes"}:
        abort(404)

    user_id = current_user.id
    if content_type == "posts":
        item = ForumPost.query.filter_by(
            id=item_id,
            author_id=user_id,
        ).first()
        if item is None:
            abort(404)
        reaction_model = (
            ForumPostLike if reaction_type == "likes" else ForumPostDislike
        )
        target_column = reaction_model.post_id
        target_title = item.subject
        target_body = item.body
        discussion_url = url_for("forum.post_detail", post_id=item.id)
        content_label = "פוסט"
        back_tab = "posts"
    elif content_type == "comments":
        item = (
            ForumComment.query.options(selectinload(ForumComment.post))
            .filter_by(id=item_id, author_id=user_id)
            .first()
        )
        if item is None:
            abort(404)
        reaction_model = (
            ForumCommentLike
            if reaction_type == "likes"
            else ForumCommentDislike
        )
        target_column = reaction_model.comment_id
        target_title = f'תגובה בפוסט “{item.post.subject}”'
        target_body = item.body
        discussion_url = url_for(
            "forum.post_detail",
            post_id=item.post_id,
            _anchor=f"comment-{item.id}",
        )
        content_label = "תגובה"
        back_tab = "comments"
    else:
        abort(404)

    reactions = (
        reaction_model.query.filter(target_column == item.id)
        .order_by(reaction_model.created_at.asc(), reaction_model.id.asc())
        .all()
    )
    return render_template(
        "forum/personal_area_reactions.html",
        active_page="personal_area",
        reactions=reactions,
        reaction_type=reaction_type,
        reaction_label="לייקים" if reaction_type == "likes" else "דיסלייקים",
        content_label=content_label,
        target_title=target_title,
        target_body=target_body,
        discussion_url=discussion_url,
        personal_area_url=url_for("forum.personal_area", tab=back_tab),
    )


@forum.post("/posts")
@login_required
@limiter.limit("20 per hour")
@limiter.limit("100 per hour", key_func=ip_rate_limit_key)
def create_post() -> Response | tuple[str, int]:
    """Validate and persist one authenticated user's discussion.

    A post may contain one image or one video, never both. If persistence
    fails after media was written, that file is removed so rejected posts
    cannot consume upload storage indefinitely. A durable
    creation ledger and user-row lock enforce ten successful discussions per
    rolling 24 hours even after deletion or across web replicas.

    :return: A redirect to the new discussion, a rendered validation response,
        HTTP 429 when the author exhausted the quota, or HTTP 503 when the
        database cannot persist the post and its ledger atomically.
    """
    raw_subject = request.form.get("subject", "")
    raw_body = request.form.get("body", "")
    image_upload = request.files.get("image")
    video_upload = request.files.get("video")
    image_filename: str | None = None
    video_filename: str | None = None
    try:
        subject = _normalized_subject(raw_subject)
        body = _normalized_body(raw_body, maximum_length=MAX_POST_BODY_LENGTH)
        if _file_was_supplied(image_upload) and _file_was_supplied(video_upload):
            raise ForumValidationError(
                "ניתן לצרף לדיון תמונה או וידאו, אך לא את שניהם."
            )
        image_filename = _store_forum_image(image_upload)
        video_filename = forum_video_service.store_forum_video(video_upload)
    except (ForumValidationError, forum_video_service.ForumVideoError) as exc:
        flash(str(exc), "error")
        return _render_index(
            status_code=getattr(exc, "status_code", 400),
            draft_subject=_safe_draft_text(raw_subject),
            draft_body=_safe_draft_text(raw_body),
        )

    moment = utc_now()
    post = ForumPost(
        author_id=current_user.id,
        subject=subject,
        body=body,
        image_filename=image_filename,
        video_filename=video_filename,
        created_at=moment,
    )
    try:
        _enforce_discussion_creation_quota(current_user.id, moment)
        db.session.add(post)
        db.session.flush()
        db.session.add(
            ForumDiscussionCreation(
                user_id=current_user.id,
                post_id=post.id,
                created_at=moment,
            )
        )
        db.session.commit()
    except ForumQuotaError as exc:
        db.session.rollback()
        _remove_stored_forum_image(image_filename)
        forum_video_service.remove_stored_forum_video(video_filename)
        flash(str(exc), "error")
        return _quota_response(
            _render_index(
                status_code=exc.status_code,
                draft_subject=_safe_draft_text(raw_subject),
                draft_body=_safe_draft_text(raw_body),
            ),
            exc,
        )
    except SQLAlchemyError:
        db.session.rollback()
        _remove_stored_forum_image(image_filename)
        forum_video_service.remove_stored_forum_video(video_filename)
        abort(503, description="The discussion could not be saved.")
    flash("הדיון פורסם בהצלחה.", "success")
    return redirect(url_for("forum.post_detail", post_id=post.id))


@forum.get("/uploads/<path:filename>")
@limiter.limit("240 per minute")
@limiter.limit("600 per minute", key_func=ip_rate_limit_key)
def uploaded_image(filename: str) -> Response:
    """Serve one previously validated and referenced forum media file.
    send_from_directory rejects any path-traversal attempt in filename
    before this view runs, and only stored, randomly generated names live
    in the upload directory in the first place.
    :param filename: Random image or video filename produced by the validators.
    :return: Stored media with an explicit allowlisted MIME type.
    """
    upload_dir = current_app.config["FORUM_UPLOAD_DIR"]
    mimetype = None
    if STORED_IMAGE_NAME_PATTERN.fullmatch(filename):
        extension = filename.rsplit(".", 1)[-1].lower()
        mimetype = IMAGE_EXTENSION_MIMETYPES.get(extension)
    if mimetype is None:
        mimetype = forum_video_service.stored_video_mimetype(filename)
    if mimetype is None:
        abort(404)
    referenced_post = ForumPost.query.with_entities(ForumPost.id).filter(
        or_(
            ForumPost.image_filename == filename,
            ForumPost.video_filename == filename,
        )
    ).first()
    referenced_comment = ForumComment.query.with_entities(ForumComment.id).filter(
        or_(
            ForumComment.image_filename == filename,
            ForumComment.video_filename == filename,
        )
    ).first()
    if referenced_post is None and referenced_comment is None:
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
@limiter.limit("150 per hour", key_func=ip_rate_limit_key)
def create_comment(post_id: int) -> Response | tuple[str, int]:
    """Create a direct comment/reply with secure optional media.

    Direct comments and replies share a maximum of ten successful creations
    per user in this discussion. The comment, durable quota ledger, and its
    one notification event commit together or all roll back. A comment accepts
    one validated image or one constrained MP4, never both. Any stored media is
    removed when validation, quota, notification, or persistence fails.

    :param post_id: Discussion receiving the new comment or reply.
    :return: A redirect after success, a rendered HTTP 400/429 response for
        invalid or over-quota input, or HTTP 503 for a database failure.
    """
    post = _post_or_404(post_id)
    raw_body = request.form.get("body", "")
    raw_parent_value = request.form.get("parent_comment_id", "")
    image_upload = request.files.get("image")
    video_upload = request.files.get("video")
    image_filename: str | None = None
    video_filename: str | None = None
    if not isinstance(raw_parent_value, str):
        flash("התגובה שאליה ניסית להגיב אינה תקינה.", "error")
        return _render_post(
            post,
            status_code=400,
            draft_comment=_safe_draft_text(raw_body),
        )
    raw_parent_id = raw_parent_value.strip()
    parent: ForumComment | None = None
    if raw_parent_id:
        try:
            parent_id = int(raw_parent_id)
        except ValueError:
            flash("התגובה שאליה ניסית להגיב אינה תקינה.", "error")
            return _render_post(
                post,
                status_code=400,
                draft_comment=_safe_draft_text(raw_body),
            )
        parent = db.session.get(ForumComment, parent_id)
        if parent is None or parent.post_id != post.id:
            flash("ניתן להגיב רק לתגובה מתוך הדיון הנוכחי.", "error")
            return _render_post(
                post,
                status_code=400,
                draft_comment=_safe_draft_text(raw_body),
            )

    try:
        body = _normalized_body(raw_body, maximum_length=MAX_COMMENT_BODY_LENGTH)
        if _file_was_supplied(image_upload) and _file_was_supplied(video_upload):
            raise ForumValidationError(
                "ניתן לצרף לתגובה תמונה או וידאו, אך לא את שניהם."
            )
        image_filename = _store_forum_image(image_upload)
        video_filename = forum_video_service.store_forum_video(video_upload)
    except (ForumValidationError, forum_video_service.ForumVideoError) as exc:
        _remove_stored_forum_image(image_filename)
        forum_video_service.remove_stored_forum_video(video_filename)
        flash(str(exc), "error")
        return _render_post(
            post,
            status_code=getattr(exc, "status_code", 400),
            draft_comment=_safe_draft_text(raw_body),
            draft_parent_id=parent.id if parent is not None else None,
        )

    moment = utc_now()
    comment = ForumComment(
        post_id=post.id,
        author_id=current_user.id,
        parent_comment_id=parent.id if parent is not None else None,
        body=body,
        image_filename=image_filename,
        video_filename=video_filename,
        created_at=moment,
    )
    try:
        _enforce_comment_creation_quota(current_user.id, post.id)
        db.session.add(comment)
        db.session.flush()
        db.session.add(
            ForumCommentCreation(
                user_id=current_user.id,
                post_id=post.id,
                comment_id=comment.id,
                created_at=moment,
            )
        )
        forum_notification_service.record_comment_notification(
            post,
            comment,
            current_user,
        )
        db.session.commit()
    except ForumQuotaError as exc:
        db.session.rollback()
        _remove_stored_forum_image(image_filename)
        forum_video_service.remove_stored_forum_video(video_filename)
        flash(str(exc), "error")
        return _quota_response(
            _render_post(
                post,
                status_code=exc.status_code,
                draft_comment=_safe_draft_text(raw_body),
                draft_parent_id=parent.id if parent is not None else None,
            ),
            exc,
        )
    except (SQLAlchemyError, ValueError):
        db.session.rollback()
        _remove_stored_forum_image(image_filename)
        forum_video_service.remove_stored_forum_video(video_filename)
        current_app.logger.exception(
            "Forum comment transaction or notification creation failed."
        )
        abort(503, description="The forum comment could not be saved.")
    flash("התגובה פורסמה בהצלחה.", "success")
    return redirect(
        url_for("forum.post_detail", post_id=post.id, _anchor=f"comment-{comment.id}")
    )


@forum.post("/posts/<int:post_id>/like")
@login_required
@limiter.limit("30 per minute")
@forum_reaction_limit
@forum_reaction_ip_limit
def toggle_post_like(post_id: int) -> Response:
    """Toggle the authenticated user's unique like on one discussion.
    Adding a like clears any existing dislike from the same user on the
    same post first, so a user can never hold both at once.
    """
    post = _post_or_404(post_id)
    like = ForumPostLike.query.filter_by(
        user_id=current_user.id,
        post_id=post.id,
    ).first()
    if like is None:
        opposite = ForumPostDislike.query.filter_by(
            user_id=current_user.id,
            post_id=post.id,
        ).first()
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
@forum_reaction_limit
@forum_reaction_ip_limit
def toggle_post_dislike(post_id: int) -> Response:
    """Toggle the authenticated user's unique dislike on one discussion.
    Adding a dislike clears any existing like the same way toggle_post_like
    clears a dislike, so the two stay mutually exclusive either direction.
    """
    post = _post_or_404(post_id)
    dislike = ForumPostDislike.query.filter_by(
        user_id=current_user.id,
        post_id=post.id,
    ).first()
    if dislike is None:
        opposite = ForumPostLike.query.filter_by(
            user_id=current_user.id,
            post_id=post.id,
        ).first()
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
@forum_reaction_limit
@forum_reaction_ip_limit
def toggle_comment_like(comment_id: int) -> Response:
    """Toggle the authenticated user's unique like on one forum comment.
    Adding a like clears any existing dislike the same way toggle_post_like
    does for posts.
    """
    comment = _comment_or_404(comment_id)
    like = ForumCommentLike.query.filter_by(
        user_id=current_user.id,
        comment_id=comment.id,
    ).first()
    if like is None:
        opposite = ForumCommentDislike.query.filter_by(
            user_id=current_user.id,
            comment_id=comment.id,
        ).first()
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
@forum_reaction_limit
@forum_reaction_ip_limit
def toggle_comment_dislike(comment_id: int) -> Response:
    """Toggle the authenticated user's unique dislike on one forum comment.
    Adding a dislike clears any existing like the same way
    toggle_comment_like clears a dislike.
    """
    comment = _comment_or_404(comment_id)
    dislike = ForumCommentDislike.query.filter_by(
        user_id=current_user.id,
        comment_id=comment.id,
    ).first()
    if dislike is None:
        opposite = ForumCommentLike.query.filter_by(
            user_id=current_user.id,
            comment_id=comment.id,
        ).first()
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
@limiter.limit("100 per hour", key_func=ip_rate_limit_key)
def delete_post(post_id: int) -> Response:
    """Delete an author's discussion and every referenced media file.

    The database deletion is committed before best-effort file cleanup so a
    filesystem problem cannot leave a deleted discussion visible. Database
    failures are rolled back and returned as a defined HTTP 503 response.

    :param post_id: Integer identifier of the discussion to delete.
    :return: A redirect to the forum index after successful deletion.
    """
    post = _post_or_404(post_id)
    if post.author_id != current_user.id and not current_user.is_admin:
        abort(403)
    image_filename = post.image_filename
    video_filename = post.video_filename
    comment_media = [
        (comment.image_filename, comment.video_filename)
        for comment in post.comments
    ]
    db.session.delete(post)
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        abort(503, description="The discussion could not be deleted.")
    _remove_stored_forum_image(image_filename)
    forum_video_service.remove_stored_forum_video(video_filename)
    for comment_image, comment_video in comment_media:
        _remove_stored_forum_image(comment_image)
        forum_video_service.remove_stored_forum_video(comment_video)
    flash("הדיון נמחק.", "success")
    return redirect(url_for("forum.index"))


@forum.post("/comments/<int:comment_id>/delete")
@login_required
@limiter.limit("20 per hour")
@limiter.limit("100 per hour", key_func=ip_rate_limit_key)
def delete_comment(comment_id: int) -> Response:
    """Delete an authorized comment while retaining unrelated replies.

    A normal author may delete only a leaf comment. A verified administrator
    may moderate any comment; deleting a non-leaf comment relies on the
    declared ``ON DELETE SET NULL`` parent link so its replies remain visible
    as root comments.
    """
    comment = _comment_or_404(comment_id)
    viewer_is_admin = current_user.is_admin
    if comment.author_id != current_user.id and not viewer_is_admin:
        abort(403)
    if (
        not viewer_is_admin
        and ForumComment.query.filter_by(parent_comment_id=comment.id).first()
        is not None
    ):
        abort(409, description="A comment with replies cannot be deleted.")
    post_id = comment.post_id
    image_filename = comment.image_filename
    video_filename = comment.video_filename
    db.session.delete(comment)
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        abort(503, description="The comment could not be deleted.")
    _remove_stored_forum_image(image_filename)
    forum_video_service.remove_stored_forum_video(video_filename)
    flash("התגובה נמחקה.", "success")
    return redirect(url_for("forum.post_detail", post_id=post_id))
