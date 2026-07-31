from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from flask import Flask
from flask.testing import FlaskClient

PROJECT_ROOT = Path(__file__).resolve().parents[1]
WEB_ROOT = PROJECT_ROOT / "stockvision_landing" / "web"
if str(WEB_ROOT) not in sys.path:
    sys.path.insert(0, str(WEB_ROOT))

from website import create_app  # noqa: E402


@pytest.fixture
def app() -> Iterator[Flask]:
    """Create an isolated application with no live network service."""
    application = create_app(
        {
            "TESTING": True,
            "LIVE_PREDICTIONS_ENABLED": False,
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
        }
    )
    yield application


@pytest.fixture
def client(app: Flask) -> FlaskClient:
    """Return a Flask test client for the isolated application."""
    return app.test_client()
