"""Periodic physical cleanup for expired temporary self-messages."""

from __future__ import annotations

import atexit
from threading import Event, Lock, Thread

from flask import Flask

from .. import db
from . import chat_media_service, chat_service


class SelfChatCleanupService:
    """Delete expired self-message rows and media on a bounded schedule."""

    def __init__(self, app: Flask, interval_seconds: float = 300.0) -> None:
        if interval_seconds <= 0:
            raise ValueError("cleanup interval must be positive")
        self._app = app
        self._interval_seconds = interval_seconds
        self._stop_event = Event()
        self._lock = Lock()
        self._thread: Thread | None = None
        self._cleanup_registered = False

    @property
    def is_running(self) -> bool:
        return bool(self._thread is not None and self._thread.is_alive())

    def start(self) -> bool:
        with self._lock:
            if self._app.testing or self.is_running:
                return False
            self._stop_event.clear()
            self._thread = Thread(
                target=self._worker_loop,
                name="stockvision-self-chat-cleanup",
                daemon=True,
            )
            self._thread.start()
            if not self._cleanup_registered:
                atexit.register(self.stop)
                self._cleanup_registered = True
            return True

    def stop(self, timeout_seconds: float = 5.0) -> bool:
        self._stop_event.set()
        thread = self._thread
        if thread is None:
            return True
        thread.join(timeout_seconds)
        return not thread.is_alive()

    def run_once(self) -> int:
        with self._app.app_context():
            filenames = chat_service.purge_expired_self_messages()
            for image_filename, video_filename in filenames:
                chat_media_service.remove_stored_chat_media(
                    image_filename, video_filename
                )
            return len(filenames)

    def _worker_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.run_once()
            except Exception as exc:
                with self._app.app_context():
                    db.session.rollback()
                self._app.logger.warning(
                    "Self-chat expiry cleanup paused: %s", type(exc).__name__
                )
            self._stop_event.wait(self._interval_seconds)
