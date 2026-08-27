"""Small fail-closed image-classifier contract used by external checks."""

from __future__ import annotations

import hashlib
import io
from dataclasses import dataclass

from PIL import Image, UnidentifiedImageError
from werkzeug.datastructures import FileStorage


ALLOWED_MIME_TYPES = {
    "image/jpeg": "JPEG",
    "image/png": "PNG",
}


class ClassifierUploadError(ValueError):
    """Represent one controlled classifier-upload validation failure."""

    def __init__(self, message: str, *, status_code: int = 400) -> None:
        """Create a safe classifier validation error.

        :param message: Human-readable validation failure.
        :param status_code: HTTP status to return for this failure.
        :return: Nothing after initialization.
        """
        super().__init__(message)
        self.status_code = status_code


@dataclass(slots=True)
class ClassifierCounters:
    """Track classifier request outcomes inside one app process."""

    successes: int = 0
    failures: int = 0


def classify_upload(file_storage: FileStorage | None) -> dict[str, object]:
    """Validate one uploaded PNG/JPEG and return a deterministic score.

    The classifier API is intentionally conservative: the multipart field must
    be named ``file``, the browser-declared MIME type must be PNG or JPEG, and
    the bytes must decode to that same supported image family. GIF, text, empty
    input, and MIME-disguised uploads are rejected before any score is emitted.

    :param file_storage: Multipart file under the required ``file`` field.
    :return: JSON-serializable classifier result with a score in ``[0, 1]``.
    :raises ClassifierUploadError: For missing or invalid uploads.
    """
    if file_storage is None:
        raise ClassifierUploadError("Missing multipart file field 'file'.")
    if not file_storage.filename:
        raise ClassifierUploadError("Uploaded file is empty.")

    declared_mime = (file_storage.mimetype or "").lower()
    expected_format = ALLOWED_MIME_TYPES.get(declared_mime)
    if expected_format is None:
        raise ClassifierUploadError(
            "Unsupported file type. Upload image/png or image/jpeg only.",
            status_code=415,
        )

    raw_bytes = file_storage.stream.read()
    if not raw_bytes:
        raise ClassifierUploadError("Uploaded file is empty.")

    decoded_format = _decoded_image_format(raw_bytes)
    if decoded_format not in set(ALLOWED_MIME_TYPES.values()):
        raise ClassifierUploadError(
            "Unsupported image bytes. Upload a real PNG or JPEG image only.",
            status_code=415,
        )
    if decoded_format != expected_format:
        raise ClassifierUploadError(
            "Declared MIME type does not match the uploaded image bytes.",
            status_code=415,
        )

    digest = hashlib.sha256(raw_bytes).digest()
    score = int.from_bytes(digest[:8], "big") / float(2**64 - 1)
    return {
        "label": "stock_chart",
        "score": score,
        "image_format": decoded_format.lower(),
        "content_type": declared_mime,
    }


def _decoded_image_format(raw_bytes: bytes) -> str:
    """Return Pillow's verified image format for bounded in-memory bytes."""
    try:
        with Image.open(io.BytesIO(raw_bytes)) as image:
            image.verify()
            decoded_format = image.format
    except (UnidentifiedImageError, OSError) as exc:
        raise ClassifierUploadError(
            "Uploaded file is not a valid PNG or JPEG image.",
            status_code=422,
        ) from exc
    if not isinstance(decoded_format, str):
        raise ClassifierUploadError(
            "Uploaded file is not a valid PNG or JPEG image.",
            status_code=422,
        )
    return decoded_format.upper()
