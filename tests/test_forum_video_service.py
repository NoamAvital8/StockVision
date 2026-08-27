"""Focused tests for bounded forum-video validation and malware scanning."""

from __future__ import annotations

import io
import os
import socket
import struct
from datetime import datetime, timedelta, timezone
from pathlib import Path

import av
import pytest
from flask import Flask
from flask.testing import FlaskClient
from sqlalchemy.exc import SQLAlchemyError
from werkzeug.datastructures import FileStorage

from website import db
from website.forum_models import ForumPost
from website.services import forum_video_service
from website.services import forum_video_probe

from .helpers import create_user, login_as


@pytest.fixture(autouse=True)
def isolate_video_storage(app: Flask, tmp_path: Path) -> None:
    """Keep every video test inside its own empty upload directory."""
    upload_dir = tmp_path / "forum_uploads"
    upload_dir.mkdir()
    app.config["FORUM_UPLOAD_DIR"] = str(upload_dir)


def tiny_mp4_bytes() -> bytes:
    """Encode one 16x16 frame as a genuine, very small MP4 fixture."""
    output = io.BytesIO()
    with av.open(output, mode="w", format="mp4") as container:
        stream = container.add_stream("libx264", rate=1)
        stream.width = 16
        stream.height = 16
        stream.pix_fmt = "yuv420p"
        frame = av.VideoFrame(16, 16, "yuv420p")
        for plane in frame.planes:
            plane.update(bytes(plane.buffer_size))
        for packet in stream.encode(frame):
            container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    return output.getvalue()


def policy_mp4_bytes(
    *,
    video_codec: str = "libx264",
    rate: int = 1,
    width: int = 16,
    height: int = 16,
    frame_count: int = 1,
    audio_codec: str | None = None,
) -> bytes:
    """Encode one deterministic MP4 that targets a specific media policy."""
    output = io.BytesIO()
    with av.open(output, mode="w", format="mp4") as container:
        video_stream = container.add_stream(video_codec, rate=rate)
        video_stream.width = width
        video_stream.height = height
        video_stream.pix_fmt = "yuv420p"
        audio_stream = None
        if audio_codec is not None:
            audio_stream = container.add_stream(audio_codec, rate=44_100)
            audio_stream.layout = "mono"
        for index in range(frame_count):
            frame = av.VideoFrame(width, height, "yuv420p")
            frame.pts = index
            for plane in frame.planes:
                plane.update(bytes([index % 256]) * plane.buffer_size)
            for packet in video_stream.encode(frame):
                container.mux(packet)
        for packet in video_stream.encode():
            container.mux(packet)

        if audio_stream is not None:
            audio_frame = av.AudioFrame(
                format="fltp",
                layout="mono",
                samples=1152,
            )
            audio_frame.sample_rate = 44_100
            audio_frame.pts = 0
            for plane in audio_frame.planes:
                plane.update(bytes(plane.buffer_size))
            for packet in audio_stream.encode(audio_frame):
                container.mux(packet)
            for packet in audio_stream.encode():
                container.mux(packet)
    return output.getvalue()


@pytest.mark.parametrize(
    ("policy_name", "encoding"),
    [
        ("non-H.264 codec", {"video_codec": "mpeg4"}),
        ("duration above 30 seconds", {"rate": 1, "frame_count": 31}),
        ("frame rate above 60 FPS", {"rate": 61}),
        ("width above 1920 pixels", {"width": 1936}),
        ("non-AAC audio codec", {"audio_codec": "mp3"}),
    ],
)
def test_probe_rejects_each_media_policy_violation(
    tmp_path: Path,
    policy_name: str,
    encoding: dict[str, object],
) -> None:
    """Reject real MP4 files that violate any advertised codec/size policy."""
    path = tmp_path / "policy-violation.mp4"
    path.write_bytes(policy_mp4_bytes(**encoding))

    with pytest.raises(
        forum_video_probe.InvalidForumVideo,
        match="codec|duration|frame rate|dimensions",
    ):
        forum_video_probe.probe_video(path)


def corrupt_after_first_frame_mp4_bytes() -> bytes:
    """Return H.264 whose first packet decodes but later packets are corrupt."""
    output = io.BytesIO()
    with av.open(output, mode="w", format="mp4") as container:
        stream = container.add_stream("libx264", rate=5)
        stream.width = stream.height = 64
        stream.pix_fmt = "yuv420p"
        stream.codec_context.max_b_frames = 0
        stream.options = {"preset": "ultrafast", "tune": "zerolatency"}
        for index in range(5):
            frame = av.VideoFrame(64, 64, "yuv420p")
            for plane in frame.planes:
                plane.update(bytes([index * 31]) * plane.buffer_size)
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    raw_bytes = bytearray(output.getvalue())
    with av.open(io.BytesIO(raw_bytes), mode="r") as container:
        packets = [
            (packet.pos, packet.size)
            for packet in container.demux(container.streams.video[0])
            if packet.size
        ]
    assert len(packets) >= 2
    assert all(position is not None and position >= 0 for position, _ in packets)
    for position, size in packets[1:]:
        raw_bytes[position : position + size] = b"\xff" * size
    return bytes(raw_bytes)


def video_upload(raw_bytes: bytes, filename: str = "clip.mp4") -> FileStorage:
    """Build one browser-like MP4 multipart value."""
    return FileStorage(
        stream=io.BytesIO(raw_bytes),
        filename=filename,
        content_type="video/mp4",
    )


def configure_video(app: Flask, **overrides: object) -> None:
    """Install deterministic video and scanner settings on a test app."""
    settings: dict[str, object] = {
        "FORUM_VIDEO_MAX_BYTES": 1024 * 1024,
        "FORUM_VIDEO_PROBE_TIMEOUT_SECONDS": 5,
        "CLAMAV_HOST": "",
        "CLAMAV_PORT": 3310,
        "CLAMAV_TIMEOUT_SECONDS": 2,
        "FORUM_VIDEO_VIRUS_SCAN_REQUIRED": False,
    }
    settings.update(overrides)
    app.config.update(settings)


def test_genuine_tiny_mp4_is_parsed_and_atomically_stored(app: Flask) -> None:
    """A real decoded MP4 becomes a generated public file after validation."""
    configure_video(app)
    raw_bytes = tiny_mp4_bytes()

    with app.app_context():
        stored_name = forum_video_service.store_forum_video(
            video_upload(raw_bytes)
        )

    assert stored_name is not None
    assert forum_video_service.STORED_VIDEO_NAME_PATTERN.fullmatch(stored_name)
    stored_path = Path(app.config["FORUM_UPLOAD_DIR"]) / stored_name
    assert stored_path.read_bytes() == raw_bytes
    assert not list(stored_path.parent.glob(".*.pending.mp4"))
    stored_path.unlink()


def test_hebrew_video_filename_is_accepted_and_replaced_with_uuid(
    app: Flask,
) -> None:
    """Non-Latin display names do not affect safe generated storage names."""
    configure_video(app)

    with app.app_context():
        stored_name = forum_video_service.store_forum_video(
            video_upload(tiny_mp4_bytes(), filename="קליפ.mp4")
        )

    assert stored_name is not None
    assert forum_video_service.STORED_VIDEO_NAME_PATTERN.fullmatch(stored_name)
    (Path(app.config["FORUM_UPLOAD_DIR"]) / stored_name).unlink()


def test_corruption_after_first_frame_is_rejected(app: Flask) -> None:
    """Validation decodes the complete stream, not merely an innocent prefix."""
    configure_video(app)

    with app.app_context(), pytest.raises(
        forum_video_service.ForumVideoError
    ) as caught:
        forum_video_service.store_forum_video(
            video_upload(corrupt_after_first_frame_mp4_bytes())
        )

    assert caught.value.status_code == 422
    assert not list(Path(app.config["FORUM_UPLOAD_DIR"]).glob("*.mp4"))


@pytest.mark.parametrize(
    ("raw_bytes", "filename", "content_type", "expected_status"),
    [
        (b"not a video", "clip.mp4", "video/mp4", 422),
        (b"not a video", "clip.exe", "video/mp4", 415),
        (b"not a video", "clip.mp4", "application/octet-stream", 415),
        (b"", "clip.mp4", "video/mp4", 400),
    ],
)
def test_invalid_video_contract_is_rejected_without_storage(
    app: Flask,
    raw_bytes: bytes,
    filename: str,
    content_type: str,
    expected_status: int,
) -> None:
    """Empty, disguised, mismatched, and corrupt files never become public."""
    configure_video(app)
    upload = FileStorage(
        stream=io.BytesIO(raw_bytes),
        filename=filename,
        content_type=content_type,
    )

    with app.app_context(), pytest.raises(
        forum_video_service.ForumVideoError
    ) as caught:
        forum_video_service.store_forum_video(upload)

    assert caught.value.status_code == expected_status
    upload_dir = Path(app.config["FORUM_UPLOAD_DIR"])
    assert not list(upload_dir.glob("*.mp4"))
    assert not list(upload_dir.glob(".*.pending.mp4"))


def test_video_above_one_megabyte_cap_returns_413(app: Flask) -> None:
    """The service reads only one byte past its tiny limit before rejecting."""
    configure_video(app, FORUM_VIDEO_MAX_BYTES=32)
    raw_bytes = tiny_mp4_bytes()

    with app.app_context(), pytest.raises(
        forum_video_service.ForumVideoError
    ) as caught:
        forum_video_service.store_forum_video(video_upload(raw_bytes))

    assert caught.value.status_code == 413


@pytest.mark.parametrize(
    "required_flag",
    ("FORUM_MEDIA_VIRUS_SCAN_REQUIRED", "FORUM_VIDEO_VIRUS_SCAN_REQUIRED"),
)
def test_required_scanner_configuration_fails_closed(
    app: Flask,
    required_flag: str,
) -> None:
    """Required malware scanning cannot silently degrade when clamd is absent."""
    configure_video(app, **{required_flag: True})

    with app.app_context(), pytest.raises(
        forum_video_service.ForumVideoError
    ) as caught:
        forum_video_service.store_forum_video(video_upload(tiny_mp4_bytes()))

    assert caught.value.status_code == 503
    assert not list(Path(app.config["FORUM_UPLOAD_DIR"]).glob("*.mp4"))


class FakeClamSocket:
    """Minimal context-managed socket recording the clamd INSTREAM request."""

    def __init__(self, reply: bytes) -> None:
        self.reply = reply
        self.sent = bytearray()
        self.timeout: float | None = None

    def __enter__(self) -> "FakeClamSocket":
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def settimeout(self, timeout: float) -> None:
        self.timeout = timeout

    def sendall(self, value: bytes) -> None:
        self.sent.extend(value)

    def recv(self, maximum: int) -> bytes:
        chunk = self.reply[:maximum]
        self.reply = self.reply[maximum:]
        return chunk


def test_clamav_instream_protocol_accepts_only_clean_result(
    app: Flask,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A bounded private clamd stream and exact OK response permit parsing."""
    configure_video(app, CLAMAV_HOST="clamav.internal")
    fake_socket = FakeClamSocket(b"stream: OK\0")
    monkeypatch.setattr(
        forum_video_service.socket,
        "create_connection",
        lambda *args, **kwargs: fake_socket,
    )
    payload = b"safe video bytes"

    with app.app_context():
        forum_video_service._scan_with_clamav(payload)

    assert fake_socket.timeout == 2
    assert fake_socket.sent.startswith(b"zINSTREAM\0")
    assert fake_socket.sent.endswith(struct.pack(">I", 0))
    assert struct.pack(">I", len(payload)) + payload in fake_socket.sent


def test_configured_clamav_ping_reports_healthy_readiness(
    app: Flask,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Readiness verifies the private daemon rather than trusting host text."""
    configure_video(app, CLAMAV_HOST="clamav.internal")
    fake_socket = FakeClamSocket(b"PONG\0")
    monkeypatch.setattr(
        forum_video_service.socket,
        "create_connection",
        lambda *args, **kwargs: fake_socket,
    )

    with app.app_context():
        health = forum_video_service.video_scanner_health()

    assert health == forum_video_service.VideoScannerHealth(
        configured=True,
        required=False,
        ready=True,
        health="healthy",
    )
    assert fake_socket.sent == b"zPING\0"


def test_invalid_clamav_port_is_a_controlled_configuration_failure(
    app: Flask,
) -> None:
    """An out-of-range TCP port cannot escape as an unhandled OverflowError."""
    configure_video(app, CLAMAV_HOST="clamav.internal", CLAMAV_PORT=70_000)

    with app.app_context(), pytest.raises(
        forum_video_service.ForumVideoError
    ) as caught:
        forum_video_service._scan_with_clamav(b"candidate")

    assert caught.value.status_code == 503


@pytest.mark.parametrize(
    ("reply", "expected_status"),
    [
        (b"stream: Eicar-Test-Signature FOUND\0", 422),
        (b"stream: scanner error ERROR\0", 503),
        (b"unterminated response", 503),
    ],
)
def test_clamav_infected_or_invalid_results_fail_closed(
    app: Flask,
    monkeypatch: pytest.MonkeyPatch,
    reply: bytes,
    expected_status: int,
) -> None:
    """Infected, errored, and malformed scanner replies never pass validation."""
    configure_video(app, CLAMAV_HOST="clamav.internal")
    monkeypatch.setattr(
        forum_video_service.socket,
        "create_connection",
        lambda *args, **kwargs: FakeClamSocket(reply),
    )

    with app.app_context(), pytest.raises(
        forum_video_service.ForumVideoError
    ) as caught:
        forum_video_service._scan_with_clamav(b"candidate")

    assert caught.value.status_code == expected_status


def test_clamav_connection_timeout_fails_closed(
    app: Flask,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A configured scanner outage becomes a retryable service failure."""
    configure_video(app, CLAMAV_HOST="clamav.internal")

    def timeout(*args: object, **kwargs: object) -> object:
        raise socket.timeout("scanner timed out")

    monkeypatch.setattr(
        forum_video_service.socket,
        "create_connection",
        timeout,
    )

    with app.app_context(), pytest.raises(
        forum_video_service.ForumVideoError
    ) as caught:
        forum_video_service._scan_with_clamav(b"candidate")

    assert caught.value.status_code == 503


def test_forum_route_stores_renders_and_serves_valid_video(
    app: Flask,
    client: FlaskClient,
) -> None:
    """A signed-in author can publish and view one validated MP4 attachment."""
    create_user(app, "VideoWriter")
    login_as(client, "VideoWriter")
    raw_bytes = tiny_mp4_bytes()

    creation = client.post(
        "/forum/posts",
        data={
            "subject": "Validated market video",
            "body": "A very small clip attached to this discussion.",
            "video": (io.BytesIO(raw_bytes), "שוק.mp4", "video/mp4"),
        },
        content_type="multipart/form-data",
    )

    assert creation.status_code == 302
    with app.app_context():
        post = ForumPost.query.one()
        post_id = post.id
        video_filename = post.video_filename
        assert post.image_filename is None
        assert video_filename is not None
    index_html = client.get("/forum/").get_data(as_text=True)
    detail_html = client.get(f"/forum/posts/{post_id}").get_data(as_text=True)
    assert 'name="video"' in index_html
    assert "MP4 עם H.264/AAC" in index_html
    assert "<video" in index_html
    assert "<video" in detail_html
    assert "controls" in detail_html
    served = client.get(f"/forum/uploads/{video_filename}")
    assert served.status_code == 200
    assert served.mimetype == "video/mp4"
    assert served.data == raw_bytes
    served.close()

    deletion = client.post(f"/forum/posts/{post_id}/delete")
    assert deletion.status_code == 302
    assert not (Path(app.config["FORUM_UPLOAD_DIR"]) / video_filename).exists()


def test_post_rejects_image_and_video_together_without_partial_storage(
    app: Flask,
    client: FlaskClient,
) -> None:
    """The one-attachment contract is enforced before either file is written."""
    create_user(app, "OneAttachmentWriter")
    login_as(client, "OneAttachmentWriter")
    upload_dir = Path(app.config["FORUM_UPLOAD_DIR"])
    files_before = {path.name for path in upload_dir.iterdir()}

    response = client.post(
        "/forum/posts",
        data={
            "subject": "Too many attachments",
            "body": "This request must be rejected without a partial post.",
            "image": (io.BytesIO(b"not read"), "image.png", "image/png"),
            "video": (
                io.BytesIO(tiny_mp4_bytes()),
                "clip.mp4",
                "video/mp4",
            ),
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 400
    with app.app_context():
        assert ForumPost.query.count() == 0
    assert {path.name for path in upload_dir.iterdir()} == files_before


def test_video_is_removed_when_post_database_commit_fails(
    app: Flask,
    client: FlaskClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A post transaction failure cannot leave its validated video orphaned."""
    create_user(app, "VideoRollbackWriter")
    login_as(client, "VideoRollbackWriter")
    upload_dir = Path(app.config["FORUM_UPLOAD_DIR"])
    files_before = {path.name for path in upload_dir.iterdir()}

    def fail_commit() -> None:
        raise SQLAlchemyError("forced post commit failure")

    monkeypatch.setattr(db.session, "commit", fail_commit)
    response = client.post(
        "/forum/posts",
        data={
            "subject": "Rollback this video",
            "body": "The file must be removed after a database failure.",
            "video": (
                io.BytesIO(tiny_mp4_bytes()),
                "clip.mp4",
                "video/mp4",
            ),
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 503
    assert {path.name for path in upload_dir.iterdir()} == files_before


def test_unreferenced_generated_video_is_not_public(
    app: Flask,
    client: FlaskClient,
) -> None:
    """A known orphan filename stays inaccessible even if cleanup once failed."""
    filename = "d" * 32 + ".mp4"
    path = Path(app.config["FORUM_UPLOAD_DIR"]) / filename
    path.write_bytes(tiny_mp4_bytes())
    try:
        response = client.get(f"/forum/uploads/{filename}")
    finally:
        path.unlink(missing_ok=True)

    assert response.status_code == 404


def test_startup_reconciliation_removes_only_stale_unreferenced_videos(
    app: Flask,
) -> None:
    """Crash leftovers are reclaimed without racing recent or referenced files."""
    upload_dir = Path(app.config["FORUM_UPLOAD_DIR"])
    pending = upload_dir / ("." + "1" * 32 + ".pending.mp4")
    orphan = upload_dir / ("2" * 32 + ".mp4")
    referenced = upload_dir / ("3" * 32 + ".mp4")
    recent = upload_dir / ("4" * 32 + ".mp4")
    for path in (pending, orphan, referenced, recent):
        path.write_bytes(b"test")
    moment = datetime(2026, 8, 25, 12, tzinfo=timezone.utc)
    old_timestamp = (moment - timedelta(hours=2)).timestamp()
    for path in (pending, orphan, referenced):
        os.utime(path, (old_timestamp, old_timestamp))
    recent_timestamp = (moment - timedelta(minutes=5)).timestamp()
    os.utime(recent, (recent_timestamp, recent_timestamp))

    try:
        with app.app_context():
            result = forum_video_service.reconcile_video_storage(
                {referenced.name},
                now=moment,
            )

        assert result == {"pending": 1, "orphans": 1}
        assert pending.exists() is False
        assert orphan.exists() is False
        assert referenced.exists() is True
        assert recent.exists() is True
    finally:
        for path in (pending, orphan, referenced, recent):
            path.unlink(missing_ok=True)
