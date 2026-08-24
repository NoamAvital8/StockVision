"""Adversarial-input coverage for the forum: injection payloads, disguised
and oversized file uploads, image decompression bombs, and the fast
(non-sleeping) rate-limit checks that back all of it.
"""

from __future__ import annotations

import io
import struct
import zlib
from pathlib import Path
from uuid import uuid4

import pytest
from flask import Flask
from flask.testing import FlaskClient
from PIL import Image
from sqlalchemy.exc import OperationalError
from werkzeug.datastructures import FileStorage

from website import create_app, db
from website.forum import ForumImageError, _store_forum_image, forum
from website.forum_models import ForumDiscussionCreation, ForumPost

from .helpers import create_user, login_as


SQL_INJECTION_PAYLOADS = [
    "'; DROP TABLE forum_post; --",
    "' OR '1'='1",
    "1; SELECT * FROM \"user\"",
]
SCRIPT_INJECTION_PAYLOADS = [
    "<script>alert('xss')</script>",
    "<img src=x onerror=alert(1)>",
    "<svg/onload=alert(1)>",
]


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    """Build one length-prefixed, CRC-checked PNG chunk.
    :param chunk_type: Four-byte ASCII chunk type, for example b"IHDR".
    :param data: Raw chunk payload bytes.
    :return: The chunk exactly as it must appear inside a PNG file.
    """
    return (
        struct.pack(">I", len(data))
        + chunk_type
        + data
        + struct.pack(">I", zlib.crc32(chunk_type + data) & 0xFFFFFFFF)
    )


def _decompression_bomb_png_bytes(width: int, height: int) -> bytes:
    """Build a structurally valid but pixel-less PNG that only declares an
    enormous width and height in its header. This is the classic
    "decompression bomb" shape: the file on disk is tiny, but a naive
    decoder that trusts the declared resolution can be pushed to allocate
    gigabytes of pixel memory.
    :param width: Declared image width in pixels.
    :param height: Declared image height in pixels.
    :return: Complete PNG bytes (signature + IHDR + IEND, no pixel data).
    """
    signature = b"\x89PNG\r\n\x1a\n"
    ihdr_data = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return signature + _png_chunk(b"IHDR", ihdr_data) + _png_chunk(b"IEND", b"")


def _tiny_valid_png_bytes() -> bytes:
    """Return a genuine, fully decodable 1x1 transparent PNG.
    :return: Complete, valid PNG bytes.
    """
    return (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00"
        b"\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
    )


def _tiny_valid_image_bytes(image_format: str) -> bytes:
    """Encode a genuine two-pixel image in one supported Pillow format.

    :param image_format: Pillow encoder name such as ``PNG`` or ``WEBP``.
    :return: Complete encoded bytes for the requested image format.
    """
    output = io.BytesIO()
    mode = "RGB" if image_format == "JPEG" else "RGBA"
    color = (30, 90, 150) if mode == "RGB" else (30, 90, 150, 255)
    image = Image.new(mode, (2, 1), color)
    image.save(output, format=image_format)
    return output.getvalue()


@pytest.fixture
def forum_app(app: Flask) -> Flask:
    """Register the isolated forum blueprint on the standard test app.
    :param app: Function-scoped Flask application from conftest.
    :return: The same application with forum routes and tables available.
    """
    if forum.name not in app.blueprints:
        app.register_blueprint(forum)
    with app.app_context():
        db.create_all()
    return app


@pytest.fixture
def forum_client(forum_app: Flask) -> FlaskClient:
    """Return a client whose application exposes forum routes.
    :param forum_app: Flask application with the forum blueprint registered.
    :return: A Flask test client bound to that application.
    """
    return forum_app.test_client()


@pytest.mark.parametrize("payload", SQL_INJECTION_PAYLOADS)
def test_sql_injection_payloads_are_stored_as_literal_text(
    forum_app: Flask,
    forum_client: FlaskClient,
    payload: str,
) -> None:
    """A SQL-injection string in a post body is treated as plain data by
    the ORM's parameterized queries: it is stored and rendered back
    unchanged, the request never errors, and no table is dropped.
    """
    create_user(forum_app, "InjectionWriter")
    login_as(forum_client, "InjectionWriter")

    response = forum_client.post(
        "/forum/posts",
        data={"subject": "Injection check", "body": payload},
    )
    assert response.status_code == 302

    with forum_app.app_context():
        stored = ForumPost.query.one()
        assert stored.body == payload

    listing = forum_client.get("/forum/")
    assert listing.status_code == 200


@pytest.mark.parametrize("payload", SCRIPT_INJECTION_PAYLOADS)
def test_script_injection_payloads_are_escaped_on_render(
    forum_app: Flask,
    forum_client: FlaskClient,
    payload: str,
) -> None:
    """A script/markup payload in a post body must never appear unescaped
    in rendered HTML, on the index page or the post detail page.
    """
    create_user(forum_app, "MarkupWriter")
    login_as(forum_client, "MarkupWriter")

    creation = forum_client.post(
        "/forum/posts",
        data={"subject": "Markup check", "body": payload},
    )
    assert creation.status_code == 302

    for page in (forum_client.get("/forum/"), forum_client.get(creation.headers["Location"])):
        assert page.status_code == 200
        body_text = page.get_data(as_text=True)
        # The raw payload (with live "<"/">") must never appear verbatim;
        # Jinja's autoescape turning it into inert "&lt;...&gt;" text is the
        # expected, safe outcome and is not itself a failure.
        assert payload not in body_text
        assert "<script>" not in body_text
        assert "<img src=x" not in body_text
        assert "<svg/onload" not in body_text


def test_unsupported_file_extension_is_rejected(
    forum_app: Flask,
    forum_client: FlaskClient,
) -> None:
    """An executable disguised with any content is rejected purely on its
    extension, before any image decoding is attempted.
    """
    create_user(forum_app, "UploadWriter")
    login_as(forum_client, "UploadWriter")

    response = forum_client.post(
        "/forum/posts",
        data={
            "subject": "Bad extension",
            "body": "Body",
            "image": (io.BytesIO(b"MZ\x90\x00fake-binary"), "payload.exe"),
        },
        content_type="multipart/form-data",
    )
    assert response.status_code == 415
    with forum_app.app_context():
        assert ForumPost.query.count() == 0
        assert ForumDiscussionCreation.query.count() == 0


def test_disguised_non_image_with_allowed_extension_is_rejected(
    forum_app: Flask,
    forum_client: FlaskClient,
) -> None:
    """A plain-text file renamed to .jpg is rejected: the extension
    allow-list alone is not trusted, the actual bytes must decode as a
    real image.
    """
    create_user(forum_app, "DisguiseWriter")
    login_as(forum_client, "DisguiseWriter")

    response = forum_client.post(
        "/forum/posts",
        data={
            "subject": "Disguised file",
            "body": "Body",
            "image": (io.BytesIO(b"just plain text, not a jpeg"), "photo.jpg"),
        },
        content_type="multipart/form-data",
    )
    assert response.status_code == 422
    with forum_app.app_context():
        assert ForumPost.query.count() == 0


def test_encoded_image_format_must_match_filename_extension(
    forum_app: Flask,
    forum_client: FlaskClient,
) -> None:
    """Reject a real image served under a conflicting content-type extension.

    :param forum_app: Flask application with an isolated forum database.
    :param forum_client: Client used to submit the mismatched upload.
    :return: Nothing. Assertions verify HTTP 415 and no persisted post.
    """
    create_user(forum_app, "MismatchedImageWriter")
    login_as(forum_client, "MismatchedImageWriter")

    response = forum_client.post(
        "/forum/posts",
        data={
            "subject": "Mismatched image",
            "body": "Body",
            "image": (io.BytesIO(_tiny_valid_image_bytes("PNG")), "photo.jpg"),
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 415
    with forum_app.app_context():
        assert ForumPost.query.count() == 0


def test_empty_image_file_returns_defined_bad_request(
    forum_app: Flask,
    forum_client: FlaskClient,
) -> None:
    """Reject an empty allowed-extension file with HTTP 400.

    :param forum_app: Flask application with an isolated forum database.
    :param forum_client: Client used to submit the empty upload.
    :return: Nothing. Assertions verify the defined status and no persistence.
    """
    create_user(forum_app, "EmptyImageWriter")
    login_as(forum_client, "EmptyImageWriter")

    response = forum_client.post(
        "/forum/posts",
        data={
            "subject": "Empty image",
            "body": "Body",
            "image": (io.BytesIO(b""), "empty.png"),
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 400
    with forum_app.app_context():
        assert ForumPost.query.count() == 0


def test_non_string_upload_filename_returns_defined_bad_request(
    forum_app: Flask,
) -> None:
    """Validate filename type before sanitizing or splitting its value.

    :param forum_app: Flask application providing upload configuration.
    :return: Nothing. Assertions verify the defined HTTP 400 image error.
    """
    malformed_upload = FileStorage(
        stream=io.BytesIO(_tiny_valid_png_bytes()),
        filename="valid.png",
    )
    malformed_upload.filename = 123  # type: ignore[assignment]

    with forum_app.app_context(), pytest.raises(ForumImageError) as error:
        _store_forum_image(malformed_upload)

    assert error.value.status_code == 400


def test_oversized_image_upload_is_rejected() -> None:
    """An image over the configured per-file limit is rejected with 413
    and never written to disk or the database, using a small configured
    limit so the test does not need to build a multi-megabyte payload.
    """
    application = create_app(
        {
            "TESTING": True,
            "LIVE_PREDICTIONS_ENABLED": False,
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "FORUM_IMAGE_MAX_BYTES": 256,
        }
    )
    if forum.name not in application.blueprints:
        application.register_blueprint(forum)
    with application.app_context():
        db.create_all()
    client = application.test_client()
    create_user(application, "OversizedWriter")
    login_as(client, "OversizedWriter")

    response = client.post(
        "/forum/posts",
        data={
            "subject": "Too big",
            "body": "Body",
            "image": (io.BytesIO(b"x" * 500), "big.png"),
        },
        content_type="multipart/form-data",
    )
    assert response.status_code == 413
    with application.app_context():
        assert ForumPost.query.count() == 0


def test_image_decompression_bomb_is_rejected_without_decoding_pixels(
    forum_app: Flask,
    forum_client: FlaskClient,
) -> None:
    """A PNG whose header declares an absurd resolution is rejected from
    its metadata alone (422), never allocating the declared pixel buffer.
    """
    create_user(forum_app, "BombWriter")
    login_as(forum_client, "BombWriter")

    bomb_bytes = _decompression_bomb_png_bytes(width=30_000, height=30_000)
    response = forum_client.post(
        "/forum/posts",
        data={
            "subject": "Suspicious image",
            "body": "Body",
            "image": (io.BytesIO(bomb_bytes), "huge.png"),
        },
        content_type="multipart/form-data",
    )
    assert response.status_code == 422
    with forum_app.app_context():
        assert ForumPost.query.count() == 0


def test_valid_small_image_is_stored_and_served(
    forum_app: Flask,
    forum_client: FlaskClient,
) -> None:
    """A genuine small image is accepted, persisted under a random
    filename (never the attacker-controlled original name), and served
    back through the dedicated read-only upload route.
    """
    create_user(forum_app, "PhotoWriter")
    login_as(forum_client, "PhotoWriter")

    response = forum_client.post(
        "/forum/posts",
        data={
            "subject": "Real photo",
            "body": "Body",
            "image": (io.BytesIO(_tiny_valid_png_bytes()), "../../etc/passwd.png"),
        },
        content_type="multipart/form-data",
    )
    assert response.status_code == 302

    with forum_app.app_context():
        stored = ForumPost.query.one()
        assert stored.image_filename is not None
        assert "/" not in stored.image_filename
        assert ".." not in stored.image_filename

    served = forum_client.get(f"/forum/uploads/{stored.image_filename}")
    assert served.status_code == 200
    assert served.data == _tiny_valid_png_bytes()


@pytest.mark.parametrize(
    ("extension", "image_format", "expected_mimetype"),
    [
        ("png", "PNG", "image/png"),
        ("jpg", "JPEG", "image/jpeg"),
        ("jpeg", "JPEG", "image/jpeg"),
        ("gif", "GIF", "image/gif"),
        ("webp", "WEBP", "image/webp"),
    ],
)
def test_every_supported_image_type_is_stored_and_served(
    forum_app: Flask,
    forum_client: FlaskClient,
    extension: str,
    image_format: str,
    expected_mimetype: str,
) -> None:
    """Accept and serve each documented image format with its real MIME type.

    :param forum_app: Flask application with an isolated forum database.
    :param forum_client: Client used to upload and retrieve the image.
    :param extension: Supported filename extension submitted by the client.
    :param image_format: Matching Pillow encoder used to build genuine bytes.
    :param expected_mimetype: MIME type expected from the download response.
    :return: Nothing. Assertions verify persistence, bytes, and content type.
    """
    create_user(forum_app, "SupportedImageWriter")
    login_as(forum_client, "SupportedImageWriter")
    image_bytes = _tiny_valid_image_bytes(image_format)

    creation = forum_client.post(
        "/forum/posts",
        data={
            "subject": f"Supported {extension} image",
            "body": "Body",
            "image": (io.BytesIO(image_bytes), f"photo.{extension}"),
        },
        content_type="multipart/form-data",
    )

    assert creation.status_code == 302
    with forum_app.app_context():
        stored = ForumPost.query.one()
        assert stored.image_filename is not None
        assert stored.image_filename.endswith(f".{extension}")
        post_id = stored.id
        stored_filename = stored.image_filename

    served = forum_client.get(f"/forum/uploads/{stored_filename}")
    assert served.status_code == 200
    assert served.mimetype == expected_mimetype
    assert served.data == image_bytes
    assert forum_client.post(f"/forum/posts/{post_id}/delete").status_code == 302


def test_upload_storage_failure_returns_defined_service_unavailable(
    forum_app: Flask,
    forum_client: FlaskClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Convert an upload-directory permission failure into HTTP 503.

    :param forum_app: Flask application with an isolated forum database.
    :param forum_client: Client used to submit a genuine image.
    :param monkeypatch: Pytest helper used to deny the filesystem write.
    :return: Nothing. Assertions verify a controlled response and rollback.
    """
    create_user(forum_app, "UnavailableStorageWriter")
    login_as(forum_client, "UnavailableStorageWriter")

    def deny_write(path: Path, data: bytes) -> int:
        """Simulate the Docker volume permission error from the bug report.

        :param path: Destination path supplied by the upload service.
        :param data: Validated image bytes that would have been written.
        :return: Nothing; this helper always raises ``PermissionError``.
        """
        del path, data
        raise PermissionError("upload volume is read-only")

    monkeypatch.setattr(Path, "write_bytes", deny_write)
    response = forum_client.post(
        "/forum/posts",
        data={
            "subject": "Storage unavailable",
            "body": "Body",
            "image": (io.BytesIO(_tiny_valid_png_bytes()), "photo.png"),
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 503
    assert "לא ניתן לשמור את התמונה כרגע" in response.get_data(as_text=True)
    with forum_app.app_context():
        assert ForumPost.query.count() == 0


def test_deleting_post_removes_its_stored_image(
    forum_app: Flask,
    forum_client: FlaskClient,
) -> None:
    """Delete an image-backed post without leaving private upload bytes.

    :param forum_app: Flask application with an isolated upload directory.
    :param forum_client: Authenticated-capable client bound to ``forum_app``.
    :return: Nothing. Assertions verify both database and filesystem cleanup.
    """
    create_user(forum_app, "CleanupWriter")
    login_as(forum_client, "CleanupWriter")
    creation = forum_client.post(
        "/forum/posts",
        data={
            "subject": "Temporary photo",
            "body": "Body",
            "image": (io.BytesIO(_tiny_valid_png_bytes()), "temporary.png"),
        },
        content_type="multipart/form-data",
    )
    assert creation.status_code == 302

    with forum_app.app_context():
        stored = ForumPost.query.one()
        post_id = stored.id
        image_path = Path(forum_app.config["FORUM_UPLOAD_DIR"]) / str(
            stored.image_filename
        )
        assert image_path.is_file()

    deletion = forum_client.post(f"/forum/posts/{post_id}/delete")

    assert deletion.status_code == 302
    assert image_path.exists() is False
    with forum_app.app_context():
        assert db.session.get(ForumPost, post_id) is None


def test_post_database_failure_returns_503_and_removes_written_image(
    forum_app: Flask,
    forum_client: FlaskClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Roll back a failed post and clean its already-written image.

    :param forum_app: Flask application with an isolated upload directory.
    :param forum_client: Authenticated-capable client bound to ``forum_app``.
    :param monkeypatch: Pytest helper used to inject the database failure.
    :return: Nothing. Assertions verify HTTP 503 and complete cleanup.
    """
    create_user(forum_app, "FailedUploadWriter")
    login_as(forum_client, "FailedUploadWriter")
    upload_dir = Path(forum_app.config["FORUM_UPLOAD_DIR"])
    files_before_request = {path.name for path in upload_dir.iterdir()}
    with forum_app.app_context():
        session_class = type(db.session())

    def fail_commit(session: object) -> None:
        """Raise a controlled database outage from the ORM commit boundary.

        :param session: SQLAlchemy session supplied by the patched method.
        :return: Nothing; this helper always raises ``OperationalError``.
        """
        del session
        raise OperationalError("INSERT forum_post", {}, RuntimeError("offline"))

    monkeypatch.setattr(session_class, "commit", fail_commit)
    response = forum_client.post(
        "/forum/posts",
        data={
            "subject": "Database outage",
            "body": "Body",
            "image": (io.BytesIO(_tiny_valid_png_bytes()), "temporary.png"),
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 503
    assert {path.name for path in upload_dir.iterdir()} == files_before_request
    with forum_app.app_context():
        assert ForumPost.query.count() == 0
        assert ForumDiscussionCreation.query.count() == 0


def test_forum_upload_endpoint_is_rate_limited_without_sleeping() -> None:
    """Repeated malicious/invalid uploads against the same route hit the
    existing per-user creation budget, proving spam protection covers the
    upload path too. Every request fires back-to-back inside the fixed
    window; the assertion never sleeps in real time.
    """
    application = create_app(
        {
            "TESTING": True,
            "LIVE_PREDICTIONS_ENABLED": False,
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "RATELIMIT_ENABLED": True,
            "RATELIMIT_KEY_PREFIX": f"forum-upload-{uuid4().hex}",
        }
    )
    if forum.name not in application.blueprints:
        application.register_blueprint(forum)
    with application.app_context():
        db.create_all()
    client = application.test_client()
    create_user(application, "SpamUploader")
    login_as(client, "SpamUploader")

    responses = [
        client.post(
            "/forum/posts",
            data={
                "subject": f"Spam attempt {index}",
                "body": "Body",
                "image": (io.BytesIO(b"not an image"), "spam.png"),
            },
            content_type="multipart/form-data",
        )
        for index in range(21)
    ]

    # The first 20 requests are validated normally (and rejected as bad
    # images, 422). The separate attempt budget is intentionally higher than
    # the ten-success rolling quota, so malformed traffic is still stopped
    # without making successful-quota accounting depend on validation errors.
    assert [response.status_code for response in responses[:20]] == [422] * 20
    assert responses[20].status_code == 429
