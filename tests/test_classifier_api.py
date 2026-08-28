"""Classifier upload API regression coverage for TA-facing checks."""

from __future__ import annotations

import io

import pytest
from flask.testing import FlaskClient
from PIL import Image


def _image_bytes(image_format: str) -> bytes:
    """Return a tiny valid image encoded in the requested format."""
    buffer = io.BytesIO()
    Image.new("RGB", (2, 2), color=(30, 90, 160)).save(buffer, format=image_format)
    return buffer.getvalue()


def _sized_png_bytes(width: int, height: int) -> bytes:
    """Return a synthetic PNG with controlled dimensions."""
    buffer = io.BytesIO()
    Image.new("1", (width, height), color=0).save(buffer, format="PNG")
    return buffer.getvalue()


def _post_file(
    client: FlaskClient,
    *,
    payload: bytes,
    filename: str,
    content_type: str,
    field_name: str = "file",
):
    """Submit one multipart classifier upload."""
    return client.post(
        "/classify",
        data={field_name: (io.BytesIO(payload), filename, content_type)},
        content_type="multipart/form-data",
    )


def _stats(client: FlaskClient) -> dict[str, int]:
    """Return classifier counters from the public stats endpoint."""
    payload = client.get("/classifier/stats").get_json()
    assert payload is not None
    return {
        "successes": int(payload["successes"]),
        "failures": int(payload["failures"]),
    }


def test_classifier_success_and_failure_counters_change_correctly(
    client: FlaskClient,
) -> None:
    """Successful uploads increment success and rejected uploads increment failure."""
    before = _stats(client)

    ok_response = _post_file(
        client,
        payload=_image_bytes("PNG"),
        filename="valid.png",
        content_type="image/png",
    )
    rejected_response = _post_file(
        client,
        payload=b"not an image",
        filename="fake.png",
        content_type="image/png",
    )

    after = _stats(client)
    assert ok_response.status_code == 200
    assert rejected_response.status_code == 422
    assert after["successes"] == before["successes"] + 1
    assert after["failures"] == before["failures"] + 1


def test_classifier_valid_png_response_shape_and_score_range(
    client: FlaskClient,
) -> None:
    """A valid PNG returns a bounded score and explicit image metadata."""
    response = _post_file(
        client,
        payload=_image_bytes("PNG"),
        filename="valid.png",
        content_type="image/png",
    )

    payload = response.get_json()
    assert response.status_code == 200
    assert payload is not None
    assert set(payload) == {"label", "score", "image_format", "content_type"}
    assert payload["label"] == "stock_chart"
    assert payload["image_format"] == "png"
    assert payload["content_type"] == "image/png"
    assert 0.0 <= payload["score"] <= 1.0


def test_classifier_accepts_valid_jpeg_response_shape(
    client: FlaskClient,
) -> None:
    """A normal JPEG remains accepted after strict image-size validation."""
    response = _post_file(
        client,
        payload=_image_bytes("JPEG"),
        filename="valid.jpg",
        content_type="image/jpeg",
    )

    payload = response.get_json()
    assert response.status_code == 200
    assert payload is not None
    assert payload["image_format"] == "jpeg"
    assert payload["content_type"] == "image/jpeg"


def test_classifier_rejects_text_file_disguised_as_upload(
    client: FlaskClient,
) -> None:
    """Text bytes are rejected even when the name and MIME claim PNG."""
    response = _post_file(
        client,
        payload=b"this is plain text, not a png",
        filename="fake.png",
        content_type="image/png",
    )

    assert response.status_code == 422
    assert response.get_json()["error"] == "invalid_upload"


def test_classifier_rejects_empty_file(client: FlaskClient) -> None:
    """An empty multipart file is rejected before scoring."""
    response = _post_file(
        client,
        payload=b"",
        filename="empty.png",
        content_type="image/png",
    )

    assert response.status_code == 400
    assert response.get_json()["error"] == "invalid_upload"


def test_classifier_rejects_wrong_file_field_name(client: FlaskClient) -> None:
    """The interface requires the multipart file field to be named ``file``."""
    response = _post_file(
        client,
        payload=_image_bytes("PNG"),
        filename="valid.png",
        content_type="image/png",
        field_name="image",
    )

    assert response.status_code == 400
    assert response.get_json()["error"] == "invalid_upload"


def test_classifier_rejects_invalid_mime_type(client: FlaskClient) -> None:
    """Valid PNG bytes are rejected when the declared MIME is unsupported."""
    response = _post_file(
        client,
        payload=_image_bytes("PNG"),
        filename="valid.png",
        content_type="application/octet-stream",
    )

    assert response.status_code == 415
    assert response.get_json()["error"] == "invalid_upload"


def test_classifier_rejects_valid_gif_disguised_as_png(
    client: FlaskClient,
) -> None:
    """Real GIF bytes are rejected even if filename and declared MIME claim PNG."""
    response = _post_file(
        client,
        payload=_image_bytes("GIF"),
        filename="valid.png",
        content_type="image/png",
    )

    assert response.status_code == 415
    assert response.get_json()["error"] == "invalid_upload"


@pytest.mark.parametrize(
    ("width", "height"),
    [
        (9_000, 9_000),
        (10_000, 10_000),
        (50_000, 1),
        (1, 50_000),
    ],
)
def test_classifier_rejects_oversized_image_geometry(
    client: FlaskClient,
    width: int,
    height: int,
) -> None:
    """Tiny PNG files with abusive declared dimensions fail closed."""
    response = _post_file(
        client,
        payload=_sized_png_bytes(width, height),
        filename="large-geometry.png",
        content_type="image/png",
    )

    assert response.status_code == 413
    assert response.get_json()["error"] == "invalid_upload"


def test_classifier_rejects_malformed_png(client: FlaskClient) -> None:
    """Malformed image bytes return a controlled client error."""
    response = _post_file(
        client,
        payload=b"\x89PNG\r\n\x1a\nnot enough valid png data",
        filename="broken.png",
        content_type="image/png",
    )

    assert response.status_code == 422
    assert response.get_json()["error"] == "invalid_upload"
