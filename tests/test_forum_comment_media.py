"""Secure image/video attachment coverage for forum comments and replies."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from flask import Flask
from flask.testing import FlaskClient
from sqlalchemy.exc import OperationalError

from website import db
from website.forum_models import ForumComment, ForumCommentCreation, ForumPost
from website.services import forum_video_service

from .helpers import create_user, login_as
from .test_forum_security_hardening import _tiny_valid_png_bytes
from .test_forum_video_service import tiny_mp4_bytes


@pytest.fixture
def comment_media_app(app: Flask, tmp_path: Path) -> Flask:
    """Use an isolated upload directory and deterministic media limits."""
    upload_dir = tmp_path / "forum_uploads"
    upload_dir.mkdir()
    app.config.update(
        FORUM_UPLOAD_DIR=str(upload_dir),
        FORUM_IMAGE_MAX_BYTES=2 * 1024 * 1024,
        FORUM_VIDEO_MAX_BYTES=1024 * 1024,
        FORUM_VIDEO_PROBE_TIMEOUT_SECONDS="10",
        CLAMAV_HOST="",
        FORUM_MEDIA_VIRUS_SCAN_REQUIRED=False,
        FORUM_VIDEO_VIRUS_SCAN_REQUIRED=False,
    )
    return app


@pytest.fixture
def comment_media_client(comment_media_app: Flask) -> FlaskClient:
    """Return a browser client for the isolated comment-media application."""
    return comment_media_app.test_client()


def _create_post(app: Flask, author_id: int) -> int:
    """Persist one discussion and return its identifier."""
    with app.app_context():
        post = ForumPost(
            author_id=author_id,
            subject="Comment attachment validation",
            body="A discussion used by secure comment-media tests.",
        )
        db.session.add(post)
        db.session.commit()
        return post.id


def _prepare_author(
    app: Flask,
    client: FlaskClient,
    name: str = "CommentMediaAuthor",
) -> int:
    """Create/login one author and return an owned discussion ID."""
    user = create_user(app, name)
    login_as(client, name)
    return _create_post(app, user.id)


def _comment_upload(
    client: FlaskClient,
    post_id: int,
    *,
    image: tuple[io.BytesIO, str] | tuple[io.BytesIO, str, str] | None = None,
    video: tuple[io.BytesIO, str] | tuple[io.BytesIO, str, str] | None = None,
):
    """Submit one comment with optional browser-style multipart attachments."""
    data: dict[str, object] = {"body": "Comment with one secure attachment."}
    if image is not None:
        data["image"] = image
    if video is not None:
        data["video"] = video
    return client.post(
        f"/forum/posts/{post_id}/comments",
        data=data,
        content_type="multipart/form-data",
    )


def test_comment_form_exposes_image_and_video_inputs(
    comment_media_app: Flask,
    comment_media_client: FlaskClient,
) -> None:
    """The direct-comment page advertises bounded image/video attachments."""
    post_id = _prepare_author(comment_media_app, comment_media_client)

    response = comment_media_client.get(f"/forum/posts/{post_id}")
    html = response.get_data(as_text=True)

    assert response.status_code == 200
    assert 'enctype="multipart/form-data"' in html
    assert 'name="image"' in html
    assert 'name="video"' in html
    assert "image/png,image/jpeg,image/gif,image/webp" in html
    assert "video/mp4" in html


def test_valid_comment_image_is_persisted_rendered_and_served(
    comment_media_app: Flask,
    comment_media_client: FlaskClient,
) -> None:
    """A genuine PNG receives a random name and remains publicly retrievable."""
    post_id = _prepare_author(comment_media_app, comment_media_client)
    png = _tiny_valid_png_bytes()

    response = _comment_upload(
        comment_media_client,
        post_id,
        image=(io.BytesIO(png), "evidence.png"),
    )

    assert response.status_code == 302
    with comment_media_app.app_context():
        comment = ForumComment.query.one()
        assert comment.image_filename is not None
        assert comment.video_filename is None
        filename = comment.image_filename
    detail = comment_media_client.get(f"/forum/posts/{post_id}")
    served = comment_media_client.get(f"/forum/uploads/{filename}")
    assert detail.status_code == 200
    assert filename in detail.get_data(as_text=True)
    assert served.status_code == 200
    assert served.mimetype == "image/png"
    assert served.data == png


def test_valid_comment_video_is_persisted_rendered_and_served(
    comment_media_app: Flask,
    comment_media_client: FlaskClient,
) -> None:
    """A fully decoded bounded MP4 can be attached to a comment."""
    post_id = _prepare_author(comment_media_app, comment_media_client)
    video = tiny_mp4_bytes()

    response = _comment_upload(
        comment_media_client,
        post_id,
        video=(io.BytesIO(video), "evidence.mp4", "video/mp4"),
    )

    assert response.status_code == 302
    with comment_media_app.app_context():
        comment = ForumComment.query.one()
        assert comment.image_filename is None
        assert comment.video_filename is not None
        filename = comment.video_filename
    detail = comment_media_client.get(f"/forum/posts/{post_id}")
    served = comment_media_client.get(f"/forum/uploads/{filename}")
    assert filename in detail.get_data(as_text=True)
    assert served.status_code == 200
    assert served.mimetype == "video/mp4"
    assert served.data == video


@pytest.mark.parametrize(
    ("filename", "payload", "expected_status"),
    (
        ("empty.png", b"", 400),
        ("corrupt.png", b"not an image", 422),
        ("disguised.png", b"MZ" + b"\x00" * 30, 422),
        ("unsupported.svg", b"<svg></svg>", 415),
    ),
)
def test_invalid_comment_images_have_defined_errors_and_no_side_effects(
    comment_media_app: Flask,
    comment_media_client: FlaskClient,
    filename: str,
    payload: bytes,
    expected_status: int,
) -> None:
    """Empty, corrupt, executable-disguised and unsupported images are rejected."""
    post_id = _prepare_author(comment_media_app, comment_media_client, filename)

    response = _comment_upload(
        comment_media_client,
        post_id,
        image=(io.BytesIO(payload), filename),
    )

    assert response.status_code == expected_status
    with comment_media_app.app_context():
        assert ForumComment.query.count() == 0
        assert ForumCommentCreation.query.count() == 0
    assert not list(Path(comment_media_app.config["FORUM_UPLOAD_DIR"]).iterdir())


def test_comment_image_extension_must_match_encoded_format(
    comment_media_app: Flask,
    comment_media_client: FlaskClient,
) -> None:
    """A real PNG renamed as JPEG is rejected with HTTP 415."""
    post_id = _prepare_author(comment_media_app, comment_media_client)
    response = _comment_upload(
        comment_media_client,
        post_id,
        image=(io.BytesIO(_tiny_valid_png_bytes()), "renamed.jpg"),
    )
    assert response.status_code == 415


def test_oversized_comment_image_returns_413(
    comment_media_app: Flask,
    comment_media_client: FlaskClient,
) -> None:
    """The image byte limit is enforced before decoding."""
    comment_media_app.config["FORUM_IMAGE_MAX_BYTES"] = 16
    post_id = _prepare_author(comment_media_app, comment_media_client)
    response = _comment_upload(
        comment_media_client,
        post_id,
        image=(io.BytesIO(_tiny_valid_png_bytes()), "large.png"),
    )
    assert response.status_code == 413


@pytest.mark.parametrize(
    ("upload", "expected_status"),
    (
        ((io.BytesIO(b""), "empty.mp4", "video/mp4"), 400),
        ((io.BytesIO(b"not mp4"), "corrupt.mp4", "video/mp4"), 422),
        ((io.BytesIO(b"not mp4"), "movie.avi", "video/x-msvideo"), 415),
        ((io.BytesIO(b"not mp4"), "movie.mp4", "application/octet-stream"), 415),
    ),
)
def test_invalid_comment_videos_have_defined_errors(
    comment_media_app: Flask,
    comment_media_client: FlaskClient,
    upload: tuple[io.BytesIO, str, str],
    expected_status: int,
) -> None:
    """Empty, malformed, unsupported and MIME-mismatched video files fail safely."""
    post_id = _prepare_author(comment_media_app, comment_media_client, upload[1])
    response = _comment_upload(
        comment_media_client,
        post_id,
        video=upload,
    )
    assert response.status_code == expected_status
    with comment_media_app.app_context():
        assert ForumComment.query.count() == 0


def test_oversized_comment_video_returns_413(
    comment_media_app: Flask,
    comment_media_client: FlaskClient,
) -> None:
    """The MP4 byte limit is enforced before parser work."""
    comment_media_app.config["FORUM_VIDEO_MAX_BYTES"] = 8
    post_id = _prepare_author(comment_media_app, comment_media_client)
    response = _comment_upload(
        comment_media_client,
        post_id,
        video=(io.BytesIO(b"0" * 9), "large.mp4", "video/mp4"),
    )
    assert response.status_code == 413


def test_comment_rejects_image_and_video_together_with_400(
    comment_media_app: Flask,
    comment_media_client: FlaskClient,
) -> None:
    """The route and database enforce image XOR video for each comment."""
    post_id = _prepare_author(comment_media_app, comment_media_client)
    response = _comment_upload(
        comment_media_client,
        post_id,
        image=(io.BytesIO(_tiny_valid_png_bytes()), "image.png"),
        video=(io.BytesIO(tiny_mp4_bytes()), "video.mp4", "video/mp4"),
    )
    assert response.status_code == 400
    with comment_media_app.app_context():
        assert ForumComment.query.count() == 0


@pytest.mark.parametrize("scanner_status", (422, 503))
def test_comment_image_malware_scan_failure_is_propagated(
    comment_media_app: Flask,
    comment_media_client: FlaskClient,
    monkeypatch: pytest.MonkeyPatch,
    scanner_status: int,
) -> None:
    """Infected content and unavailable required scanning fail closed."""
    post_id = _prepare_author(comment_media_app, comment_media_client)

    def reject_scan(_payload: bytes) -> None:
        raise forum_video_service.ForumVideoError(
            "הקובץ נדחה בבדיקת האבטחה.",
            status_code=scanner_status,
        )

    monkeypatch.setattr(forum_video_service, "scan_forum_media", reject_scan)
    response = _comment_upload(
        comment_media_client,
        post_id,
        image=(io.BytesIO(_tiny_valid_png_bytes()), "scan.png"),
    )

    assert response.status_code == scanner_status
    with comment_media_app.app_context():
        assert ForumComment.query.count() == 0
    assert not list(Path(comment_media_app.config["FORUM_UPLOAD_DIR"]).iterdir())


def test_comment_database_failure_removes_already_stored_media(
    comment_media_app: Flask,
    comment_media_client: FlaskClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A 503 transaction failure cannot orphan validated image bytes."""
    post_id = _prepare_author(comment_media_app, comment_media_client)
    with comment_media_app.app_context():
        session_class = type(db.session())

    def fail_commit(_session: object) -> None:
        raise OperationalError("INSERT", {}, RuntimeError("database unavailable"))

    monkeypatch.setattr(session_class, "commit", fail_commit)
    response = _comment_upload(
        comment_media_client,
        post_id,
        image=(io.BytesIO(_tiny_valid_png_bytes()), "rollback.png"),
    )

    assert response.status_code == 503
    assert not list(Path(comment_media_app.config["FORUM_UPLOAD_DIR"]).iterdir())


def test_deleting_comment_removes_its_media_file(
    comment_media_app: Flask,
    comment_media_client: FlaskClient,
) -> None:
    """Authorized comment deletion removes the referenced upload after commit."""
    post_id = _prepare_author(comment_media_app, comment_media_client)
    assert _comment_upload(
        comment_media_client,
        post_id,
        image=(io.BytesIO(_tiny_valid_png_bytes()), "delete.png"),
    ).status_code == 302
    with comment_media_app.app_context():
        comment = ForumComment.query.one()
        comment_id = comment.id
        path = Path(comment_media_app.config["FORUM_UPLOAD_DIR"]) / str(
            comment.image_filename
        )
        assert path.is_file()

    response = comment_media_client.post(f"/forum/comments/{comment_id}/delete")
    assert response.status_code == 302
    assert not path.exists()


def test_deleting_post_removes_cascaded_comment_media(
    comment_media_app: Flask,
    comment_media_client: FlaskClient,
) -> None:
    """Deleting a discussion cleans media owned by comments removed by cascade."""
    post_id = _prepare_author(comment_media_app, comment_media_client)
    assert _comment_upload(
        comment_media_client,
        post_id,
        image=(io.BytesIO(_tiny_valid_png_bytes()), "cascade.png"),
    ).status_code == 302
    with comment_media_app.app_context():
        comment = ForumComment.query.one()
        path = Path(comment_media_app.config["FORUM_UPLOAD_DIR"]) / str(
            comment.image_filename
        )
        assert path.is_file()

    response = comment_media_client.post(f"/forum/posts/{post_id}/delete")
    assert response.status_code == 302
    assert not path.exists()
