"""Private chat attachment validation, storage, and reconciliation."""

from __future__ import annotations

import io
import re
import struct
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from flask import current_app
from PIL import Image, UnidentifiedImageError
from werkzeug.datastructures import FileStorage

from . import forum_video_service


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
MAX_CHAT_IMAGE_PIXELS = 20_000_000


class ChatMediaError(ValueError):
    """Represent a safe attachment rejection and its HTTP status."""

    def __init__(self, message: str, *, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


def file_was_supplied(file_storage: FileStorage | None) -> bool:
    """Return whether a multipart field contains a named file."""
    return bool(
        file_storage is not None
        and file_storage.filename is not None
        and file_storage.filename != ""
    )


def store_chat_image(file_storage: FileStorage | None) -> str | None:
    """Validate and store one optional image in private chat storage."""
    if file_storage is None:
        return None
    original_filename = file_storage.filename
    if original_filename is None or original_filename == "":
        return None
    if not isinstance(original_filename, str):
        raise ChatMediaError("שם קובץ התמונה אינו תקין.")

    # The stored name is random, so only the original suffix is needed here.
    # ``secure_filename`` can transliterate an all-Hebrew stem to ``png`` and
    # thereby erase the separator, incorrectly rejecting ``תמונה.png``.
    extension = (
        original_filename.rsplit(".", 1)[-1].casefold()
        if "." in original_filename
        else ""
    )
    if extension not in ALLOWED_IMAGE_EXTENSIONS:
        raise ChatMediaError(
            "סוג התמונה אינו נתמך. ניתן להעלות PNG, JPG, GIF או WEBP בלבד.",
            status_code=415,
        )

    max_bytes = _positive_int_config("CHAT_IMAGE_MAX_BYTES")
    raw_bytes = file_storage.stream.read(max_bytes + 1)
    if not raw_bytes:
        raise ChatMediaError("קובץ התמונה ריק.")
    if len(raw_bytes) > max_bytes:
        raise ChatMediaError(
            f"התמונה גדולה מדי. הגודל המרבי הוא {_human_size(max_bytes)}.",
            status_code=413,
        )

    try:
        with Image.open(io.BytesIO(raw_bytes)) as image:
            width, height = image.size
            if width * height > MAX_CHAT_IMAGE_PIXELS:
                raise ChatMediaError(
                    "רזולוציית התמונה חריגה מדי.",
                    status_code=422,
                )
            if int(getattr(image, "n_frames", 1) or 1) != 1:
                raise ChatMediaError(
                    "תמונות מונפשות אינן נתמכות.",
                    status_code=422,
                )
            detected_extensions = IMAGE_FORMAT_EXTENSIONS.get(
                str(image.format or "").upper(),
                set(),
            )
            if extension not in detected_extensions:
                raise ChatMediaError(
                    "סיומת הקובץ אינה תואמת לסוג התמונה בפועל.",
                    status_code=415,
                )
            image.verify()
    except ChatMediaError:
        raise
    except (
        UnidentifiedImageError,
        Image.DecompressionBombError,
        EOFError,
        IndexError,
        OSError,
        SyntaxError,
        ValueError,
        struct.error,
    ) as exc:
        raise ChatMediaError(
            "הקובץ אינו תמונה תקינה.",
            status_code=422,
        ) from exc

    stored_name = f"{uuid.uuid4().hex}.{extension}"
    destination = Path(current_app.config["CHAT_UPLOAD_DIR"]) / stored_name
    try:
        destination.write_bytes(raw_bytes)
    except OSError as exc:
        try:
            destination.unlink(missing_ok=True)
        except OSError:
            current_app.logger.exception(
                "Could not remove a partially written chat image."
            )
        current_app.logger.exception("Chat image storage is unavailable.")
        raise ChatMediaError(
            "לא ניתן לשמור את התמונה כרגע. נסו שוב מאוחר יותר.",
            status_code=503,
        ) from exc
    return stored_name


def store_chat_video(file_storage: FileStorage | None) -> str | None:
    """Validate and store one optional video with the bounded video probe."""
    try:
        return forum_video_service.store_forum_video(
            file_storage,
            max_bytes_config="CHAT_VIDEO_MAX_BYTES",
            upload_dir_config="CHAT_UPLOAD_DIR",
        )
    except forum_video_service.ForumVideoError as exc:
        raise ChatMediaError(
            str(exc),
            status_code=exc.status_code,
        ) from exc


def remove_stored_chat_media(
    image_filename: object | None,
    video_filename: object | None,
) -> None:
    """Best-effort remove one message's application-generated attachment."""
    if isinstance(image_filename, str) and STORED_IMAGE_NAME_PATTERN.fullmatch(
        image_filename
    ):
        try:
            (Path(current_app.config["CHAT_UPLOAD_DIR"]) / image_filename).unlink(
                missing_ok=True
            )
        except OSError:
            current_app.logger.exception(
                "Could not remove orphaned chat image %s.",
                image_filename,
            )
    forum_video_service.remove_stored_forum_video(
        video_filename,
        upload_dir_config="CHAT_UPLOAD_DIR",
    )


def stored_media_mimetype(filename: object) -> str | None:
    """Return the explicit MIME type for one generated chat filename."""
    if isinstance(filename, str) and STORED_IMAGE_NAME_PATTERN.fullmatch(filename):
        return IMAGE_EXTENSION_MIMETYPES.get(filename.rsplit(".", 1)[-1].lower())
    return forum_video_service.stored_video_mimetype(filename)


def reconcile_chat_storage(
    referenced_filenames: set[str],
    *,
    now: datetime | None = None,
    grace_period: timedelta = timedelta(hours=1),
) -> dict[str, int]:
    """Remove stale chat quarantines and unreferenced private attachments."""
    if not isinstance(referenced_filenames, set) or not all(
        isinstance(name, str) for name in referenced_filenames
    ):
        raise TypeError("referenced_filenames must be a set of strings")
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    if grace_period < timedelta(0):
        raise ValueError("grace_period must not be negative")
    cutoff = (moment - grace_period).timestamp()
    removed_images = 0
    upload_dir = Path(current_app.config["CHAT_UPLOAD_DIR"])
    try:
        candidates = tuple(upload_dir.iterdir())
    except OSError:
        current_app.logger.exception("Could not inspect chat attachment storage.")
        candidates = ()
    for path in candidates:
        if (
            STORED_IMAGE_NAME_PATTERN.fullmatch(path.name) is None
            or path.name in referenced_filenames
        ):
            continue
        try:
            if path.is_file() and path.stat().st_mtime <= cutoff:
                path.unlink()
                removed_images += 1
        except OSError:
            current_app.logger.exception(
                "Could not reconcile chat image %s.",
                path.name,
            )

    video_cleanup = forum_video_service.reconcile_video_storage(
        referenced_filenames,
        now=moment,
        grace_period=grace_period,
        upload_dir_config="CHAT_UPLOAD_DIR",
    )
    return {
        "images": removed_images,
        "pending": video_cleanup["pending"],
        "videos": video_cleanup["orphans"],
    }


def _positive_int_config(name: str) -> int:
    value = current_app.config.get(name)
    if isinstance(value, bool):
        raise ChatMediaError("הגדרת מגבלת הקובץ אינה תקינה.", status_code=503)
    try:
        normalized = int(value)
    except (TypeError, ValueError) as exc:
        raise ChatMediaError(
            "הגדרת מגבלת הקובץ אינה תקינה.",
            status_code=503,
        ) from exc
    if normalized <= 0:
        raise ChatMediaError("הגדרת מגבלת הקובץ אינה תקינה.", status_code=503)
    return normalized


def _human_size(byte_count: int) -> str:
    if byte_count % (1024 * 1024) == 0:
        return f"{byte_count // (1024 * 1024)} MiB"
    return f"{byte_count} bytes"
