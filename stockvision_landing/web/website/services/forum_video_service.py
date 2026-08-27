"""Secure validation, malware scanning, and storage for forum media."""

from __future__ import annotations

import json
import os
import re
import socket
import struct
import subprocess
import sys
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from flask import current_app
from werkzeug.datastructures import FileStorage


ALLOWED_VIDEO_EXTENSION = "mp4"
ALLOWED_VIDEO_MIMETYPE = "video/mp4"
STORED_VIDEO_NAME_PATTERN = re.compile(r"^[0-9a-f]{32}\.mp4$")
PENDING_VIDEO_NAME_PATTERN = re.compile(
    r"^\.[0-9a-f]{32}\.pending\.mp4$"
)
MAX_SCANNER_REPLY_BYTES = 8 * 1024
CLAMAV_CHUNK_BYTES = 64 * 1024


class ForumVideoError(ValueError):
    """Represent one controlled video-upload failure and HTTP status."""

    def __init__(self, message: str, *, status_code: int = 400) -> None:
        """Create a safe failure suitable for a browser response.

        :param message: Hebrew explanation safe to show to the uploader.
        :param status_code: Defined HTTP response status for the failure.
        :return: Nothing after the exception is initialized.
        """
        super().__init__(message)
        self.status_code = status_code


def scan_forum_media(raw_bytes: bytes) -> None:
    """Scan validated forum image or video bytes with the configured scanner.

    The scanner is optional for local evaluation. When configured, or when
    ``FORUM_MEDIA_VIRUS_SCAN_REQUIRED`` is enabled, connection/protocol errors
    fail closed with HTTP 503 semantics and an infected result fails with 422.
    """
    _scan_with_clamav(raw_bytes)


@dataclass(frozen=True, slots=True)
class VideoScannerHealth:
    """Describe whether the configured malware scanner can accept uploads."""

    configured: bool
    required: bool
    ready: bool
    health: str


def store_forum_video(
    file_storage: FileStorage | None,
    *,
    max_bytes_config: str = "FORUM_VIDEO_MAX_BYTES",
    upload_dir_config: str = "FORUM_UPLOAD_DIR",
) -> str | None:
    """Validate, quarantine, scan, and atomically store one optional MP4.

    The application accepts only a very small MP4 file. The extension, browser
    MIME claim, ISO-BMFF signature, and an isolated PyAV parse/decode must all
    agree. When a ClamAV daemon is configured, the raw bytes are scanned before
    the media parser sees them. A configured scanner failure is fail-closed.

    :param file_storage: Multipart ``video`` field or an empty field.
    :return: Random final filename, or ``None`` when no file was supplied.
    :raises ForumVideoError: For invalid, unsafe, oversized, infected, or
        temporarily unverifiable uploads.
    """
    if file_storage is None:
        return None
    original_filename = file_storage.filename
    if original_filename is None or original_filename == "":
        return None
    if not isinstance(original_filename, str):
        raise ForumVideoError("שם קובץ הווידאו אינו תקין.")

    extension = (
        original_filename.rsplit(".", 1)[-1].lower()
        if "." in original_filename
        else ""
    )
    if extension != ALLOWED_VIDEO_EXTENSION:
        raise ForumVideoError(
            "סוג הווידאו אינו נתמך. ניתן להעלות קובץ MP4 בלבד.",
            status_code=415,
        )
    if file_storage.mimetype != ALLOWED_VIDEO_MIMETYPE:
        raise ForumVideoError(
            "סוג התוכן של הווידאו אינו תואם לקובץ MP4.",
            status_code=415,
        )

    max_bytes = _positive_int_config(max_bytes_config)
    raw_bytes = file_storage.stream.read(max_bytes + 1)
    if not raw_bytes:
        raise ForumVideoError("קובץ הווידאו ריק.")
    if len(raw_bytes) > max_bytes:
        raise ForumVideoError(
            "קובץ הווידאו גדול מדי. הגודל המרבי הוא "
            f"{_human_size(max_bytes)}.",
            status_code=413,
        )
    if not _has_mp4_file_signature(raw_bytes):
        raise ForumVideoError(
            "הקובץ אינו קובץ MP4 תקין.",
            status_code=422,
        )

    upload_dir = Path(current_app.config[upload_dir_config])
    random_stem = uuid.uuid4().hex
    pending_path = upload_dir / f".{random_stem}.pending.mp4"
    final_name = f"{random_stem}.mp4"
    final_path = upload_dir / final_name
    try:
        pending_path.write_bytes(raw_bytes)
        scan_forum_media(raw_bytes)
        _probe_video_in_subprocess(pending_path)
        os.replace(pending_path, final_path)
    except ForumVideoError:
        _remove_quarantine_file(pending_path)
        _remove_quarantine_file(final_path)
        raise
    except OSError as exc:
        _remove_quarantine_file(pending_path)
        _remove_quarantine_file(final_path)
        current_app.logger.exception("Forum video storage is unavailable.")
        raise ForumVideoError(
            "לא ניתן לשמור את הווידאו כרגע. נסו שוב מאוחר יותר.",
            status_code=503,
        ) from exc
    return final_name


def remove_stored_forum_video(
    filename: object | None,
    *,
    upload_dir_config: str = "FORUM_UPLOAD_DIR",
) -> None:
    """Best-effort remove one application-generated forum video.

    :param filename: Stored database value, treated as untrusted.
    :return: Nothing. Invalid names are ignored and failures are logged.
    """
    if not isinstance(filename, str) or not STORED_VIDEO_NAME_PATTERN.fullmatch(
        filename
    ):
        return
    path = Path(current_app.config[upload_dir_config]) / filename
    try:
        path.unlink(missing_ok=True)
    except OSError:
        current_app.logger.exception(
            "Could not remove orphaned forum video %s.",
            filename,
        )


def stored_video_mimetype(filename: object) -> str | None:
    """Return the explicit MIME type for a generated stored video name.

    :param filename: Untrusted URL path value.
    :return: ``video/mp4`` for an exact generated filename, otherwise ``None``.
    """
    if isinstance(filename, str) and STORED_VIDEO_NAME_PATTERN.fullmatch(filename):
        return ALLOWED_VIDEO_MIMETYPE
    return None


def video_scanner_health() -> VideoScannerHealth:
    """Return local/live readiness for the optional private ClamAV daemon.

    No network request is made when scanning is intentionally unconfigured.
    Once a host is configured, scanning is part of the active upload path and
    a failed PING makes readiness unhealthy even if the separate ``required``
    flag was not set. That flag controls whether an empty host is acceptable.

    :return: Typed configuration and connectivity state for ``/status``.
    """
    host = str(current_app.config.get("CLAMAV_HOST", "")).strip()
    required = bool(
        current_app.config.get("FORUM_MEDIA_VIRUS_SCAN_REQUIRED")
        or current_app.config.get("FORUM_VIDEO_VIRUS_SCAN_REQUIRED")
    )
    if not host:
        return VideoScannerHealth(
            configured=False,
            required=required,
            ready=not required,
            health="configuration_error" if required else "optional",
        )
    try:
        port = _clamav_port_config()
        timeout_seconds = _positive_float_config("CLAMAV_TIMEOUT_SECONDS")
        with socket.create_connection(
            (host, port),
            timeout=timeout_seconds,
        ) as scanner:
            scanner.settimeout(timeout_seconds)
            scanner.sendall(b"zPING\0")
            reply = _bounded_scanner_reply(scanner)
    except (ForumVideoError, OSError, TimeoutError):
        return VideoScannerHealth(
            configured=True,
            required=required,
            ready=False,
            health="unavailable",
        )
    ready = reply.rstrip(b"\0\r\n") == b"PONG"
    return VideoScannerHealth(
        configured=True,
        required=required,
        ready=ready,
        health="healthy" if ready else "unavailable",
    )


def reconcile_video_storage(
    referenced_filenames: set[str],
    *,
    now: datetime | None = None,
    grace_period: timedelta = timedelta(hours=1),
    upload_dir_config: str = "FORUM_UPLOAD_DIR",
) -> dict[str, int]:
    """Remove stale quarantines and unreferenced generated video files.

    The grace period prevents a deployment startup from deleting a file that a
    still-draining previous web process validated just before committing its
    database row. Orphan URLs are independently blocked by the serving route,
    so delaying physical cleanup does not make them public.

    :param referenced_filenames: Exact video names present in ``ForumPost``.
    :param now: Optional aware UTC time for deterministic tests.
    :param grace_period: Minimum file age eligible for reconciliation.
    :return: Counts of removed pending and orphaned files.
    """
    if not isinstance(referenced_filenames, set) or not all(
        isinstance(name, str) for name in referenced_filenames
    ):
        raise TypeError("referenced_filenames must be a set of strings")
    if grace_period.total_seconds() < 0:
        raise ValueError("grace_period cannot be negative")
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    cutoff_timestamp = (moment - grace_period).timestamp()
    removed_pending = 0
    removed_orphans = 0
    upload_dir = Path(current_app.config[upload_dir_config])
    try:
        candidates = tuple(upload_dir.iterdir())
    except OSError:
        current_app.logger.exception("Could not inspect forum video storage.")
        return {"pending": 0, "orphans": 0}

    for path in candidates:
        name = path.name
        is_pending = PENDING_VIDEO_NAME_PATTERN.fullmatch(name) is not None
        is_orphan = (
            STORED_VIDEO_NAME_PATTERN.fullmatch(name) is not None
            and name not in referenced_filenames
        )
        if not is_pending and not is_orphan:
            continue
        try:
            if not path.is_file() or path.stat().st_mtime > cutoff_timestamp:
                continue
            path.unlink()
        except OSError:
            current_app.logger.exception(
                "Could not reconcile forum video file %s.",
                name,
            )
            continue
        if is_pending:
            removed_pending += 1
        else:
            removed_orphans += 1
    return {"pending": removed_pending, "orphans": removed_orphans}


def _has_mp4_file_signature(raw_bytes: bytes) -> bool:
    """Check a bounded ISO-BMFF ``ftyp`` header before invoking a parser."""
    if len(raw_bytes) < 16 or raw_bytes[4:8] != b"ftyp":
        return False
    box_size = int.from_bytes(raw_bytes[:4], "big")
    if box_size < 16 or box_size > min(len(raw_bytes), 4096):
        return False
    major_brand = raw_bytes[8:12]
    compatible_brands = {
        raw_bytes[offset : offset + 4]
        for offset in range(16, box_size - 3, 4)
    }
    accepted_brands = {
        b"avc1",
        b"dash",
        b"isom",
        b"iso2",
        b"iso3",
        b"iso4",
        b"iso5",
        b"iso6",
        b"M4V ",
        b"mp41",
        b"mp42",
    }
    return bool({major_brand, *compatible_brands} & accepted_brands)


def _probe_video_in_subprocess(path: Path) -> None:
    """Fully parse/decode media in a resource- and timeout-bounded process."""
    timeout_seconds = _positive_float_config(
        "FORUM_VIDEO_PROBE_TIMEOUT_SECONDS"
    )
    command = [
        sys.executable,
        str(Path(__file__).with_name("forum_video_probe.py")),
        str(path),
    ]
    probe_environment = {
        "PYTHONHASHSEED": "0",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONNOUSERSITE": "1",
        "PYTHONUTF8": "1",
    }
    if os.name == "nt":
        for variable_name in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP"):
            value = os.environ.get(variable_name)
            if value:
                probe_environment[variable_name] = value
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            check=False,
            close_fds=True,
            cwd=path.parent,
            env=probe_environment,
            text=True,
            timeout=timeout_seconds,
        )
    except subprocess.TimeoutExpired as exc:
        raise ForumVideoError(
            "בדיקת הווידאו ארכה זמן רב מדי.",
            status_code=422,
        ) from exc
    except OSError as exc:
        current_app.logger.exception("The forum video probe could not start.")
        raise ForumVideoError(
            "לא ניתן לבדוק את הווידאו כרגע. נסו שוב מאוחר יותר.",
            status_code=503,
        ) from exc

    payload: object = None
    if completed.stdout and len(completed.stdout) <= 4096:
        try:
            payload = json.loads(completed.stdout)
        except json.JSONDecodeError:
            payload = None
    if completed.returncode == 0 and isinstance(payload, dict):
        if payload.get("valid") is True:
            return
    if completed.returncode == 3:
        current_app.logger.error(
            "Forum video probe is unavailable: %s",
            (completed.stderr or completed.stdout or "unknown error")[:500],
        )
        raise ForumVideoError(
            "לא ניתן לבדוק את הווידאו כרגע. נסו שוב מאוחר יותר.",
            status_code=503,
        )
    raise ForumVideoError(
        "הקובץ אינו מכיל וידאו MP4 תקין ובטוח להצגה.",
        status_code=422,
    )


def _scan_with_clamav(raw_bytes: bytes) -> None:
    """Stream bytes to a private ClamAV daemon when one is configured."""
    host = str(current_app.config.get("CLAMAV_HOST", "")).strip()
    required = bool(
        current_app.config.get("FORUM_MEDIA_VIRUS_SCAN_REQUIRED")
        or current_app.config.get("FORUM_VIDEO_VIRUS_SCAN_REQUIRED")
    )
    if not host:
        if required:
            raise ForumVideoError(
                "סריקת האבטחה של הקובץ אינה זמינה כרגע.",
                status_code=503,
            )
        return

    port = _clamav_port_config()
    timeout_seconds = _positive_float_config("CLAMAV_TIMEOUT_SECONDS")
    try:
        with socket.create_connection(
            (host, port),
            timeout=timeout_seconds,
        ) as scanner:
            scanner.settimeout(timeout_seconds)
            scanner.sendall(b"zINSTREAM\0")
            for offset in range(0, len(raw_bytes), CLAMAV_CHUNK_BYTES):
                chunk = raw_bytes[offset : offset + CLAMAV_CHUNK_BYTES]
                scanner.sendall(struct.pack(">I", len(chunk)))
                scanner.sendall(chunk)
            scanner.sendall(struct.pack(">I", 0))
            reply = _bounded_scanner_reply(scanner)
    except (OSError, TimeoutError) as exc:
        current_app.logger.warning("ClamAV forum media scan unavailable: %s", exc)
        raise ForumVideoError(
            "סריקת האבטחה של הקובץ אינה זמינה כרגע.",
            status_code=503,
        ) from exc

    normalized_reply = reply.rstrip(b"\0\r\n")
    if normalized_reply.endswith(b": OK"):
        return
    if normalized_reply.endswith(b" FOUND"):
        current_app.logger.warning("ClamAV rejected a forum media upload.")
        raise ForumVideoError(
            "הקובץ נדחה בבדיקת האבטחה.",
            status_code=422,
        )
    current_app.logger.warning(
        "ClamAV returned an unusable forum scan response: %r",
        normalized_reply[:200],
    )
    raise ForumVideoError(
        "סריקת האבטחה של הקובץ אינה זמינה כרגע.",
        status_code=503,
    )


def _bounded_scanner_reply(scanner: socket.socket) -> bytes:
    """Read one bounded NUL-terminated clamd response record."""
    reply = bytearray()
    while len(reply) <= MAX_SCANNER_REPLY_BYTES:
        chunk = scanner.recv(min(4096, MAX_SCANNER_REPLY_BYTES + 1 - len(reply)))
        if not chunk:
            break
        reply.extend(chunk)
        if b"\0" in chunk:
            break
    if not reply or len(reply) > MAX_SCANNER_REPLY_BYTES or b"\0" not in reply:
        raise OSError("ClamAV returned an invalid or oversized reply")
    return bytes(reply).split(b"\0", 1)[0]


def _positive_int_config(name: str) -> int:
    """Return one prevalidated positive integer application setting."""
    value = current_app.config.get(name)
    if isinstance(value, bool):
        raise ForumVideoError(
            "הגדרת הווידאו בשרת אינה תקינה.",
            status_code=503,
        )
    try:
        normalized = int(value)
    except (TypeError, ValueError) as exc:
        raise ForumVideoError(
            "הגדרת הווידאו בשרת אינה תקינה.",
            status_code=503,
        ) from exc
    if normalized <= 0:
        raise ForumVideoError(
            "הגדרת הווידאו בשרת אינה תקינה.",
            status_code=503,
        )
    return normalized


def _positive_float_config(name: str) -> float:
    """Return one prevalidated positive finite timeout setting."""
    value = current_app.config.get(name)
    try:
        normalized = float(value)
    except (TypeError, ValueError) as exc:
        raise ForumVideoError(
            "הגדרת הווידאו בשרת אינה תקינה.",
            status_code=503,
        ) from exc
    if not 0 < normalized <= 30:
        raise ForumVideoError(
            "הגדרת הווידאו בשרת אינה תקינה.",
            status_code=503,
        )
    return normalized


def _clamav_port_config() -> int:
    """Return a valid TCP port or a controlled configuration failure."""
    port = _positive_int_config("CLAMAV_PORT")
    if port > 65_535:
        raise ForumVideoError(
            "הגדרת סריקת הווידאו בשרת אינה תקינה.",
            status_code=503,
        )
    return port


def _human_size(byte_count: int) -> str:
    """Format the deliberately small upload cap without rounding it down."""
    if byte_count % (1024 * 1024) == 0:
        return f"{byte_count // (1024 * 1024)}MB"
    return f"{byte_count // 1024}KB"


def _remove_quarantine_file(path: Path) -> None:
    """Best-effort cleanup for a file that was never published."""
    try:
        path.unlink(missing_ok=True)
    except OSError:
        current_app.logger.exception(
            "Could not clean a quarantined forum video %s.",
            path.name,
        )
