"""Coverage for the global HTTP error envelope: JSON-preferring clients get
a consistent {"error": ..., "message": ...} body for every aborted status
code, while an ordinary browser request keeps Flask's normal HTML error
page unchanged.
"""

from __future__ import annotations

from flask import Flask
from flask.testing import FlaskClient
from sqlalchemy.exc import OperationalError

from .helpers import create_user, login_as


def test_json_client_receives_a_structured_404_envelope(client: FlaskClient) -> None:
    """A JSON-preferring client hitting a missing forum post gets a
    machine-readable error body instead of an HTML error page.
    """
    response = client.get(
        "/forum/posts/999999",
        headers={"Accept": "application/json"},
    )
    assert response.status_code == 404
    assert response.is_json
    payload = response.get_json()
    assert payload["error"] == "not_found"
    assert "message" in payload


def test_browser_request_receives_a_hebrew_html_error_page(client: FlaskClient) -> None:
    """Render website errors in Hebrew while preserving their HTTP status."""
    response = client.get("/forum/posts/999999")
    assert response.status_code == 404
    assert not response.is_json
    html = response.get_data(as_text=True)
    assert "העמוד לא נמצא" in html
    assert "Not Found" not in html


def test_json_client_receives_a_structured_403_envelope(
    app: Flask,
    client: FlaskClient,
) -> None:
    """A JSON-preferring client blocked by an authorization check gets the
    same structured envelope as any other handled status code.
    """
    from website import db
    from website.forum_models import ForumPost

    owner = create_user(app, "PostOwner")
    with app.app_context():
        post = ForumPost(author_id=owner.id, subject="Owner only", body="Body")
        db.session.add(post)
        db.session.commit()
        post_id = post.id

    create_user(app, "OtherUser")
    login_as(client, "OtherUser")

    response = client.post(
        f"/forum/posts/{post_id}/delete",
        headers={"Accept": "application/json"},
    )
    assert response.status_code == 403
    payload = response.get_json()
    assert payload["error"] == "forbidden"


def test_json_client_receives_a_structured_429_envelope(app: Flask) -> None:
    """A JSON-preferring client that trips a route rate limit still gets
    the structured envelope, and the rate-limit headers Flask-Limiter adds
    are preserved either way.
    """
    from website import create_app
    from website.forum import forum

    application = create_app(
        {
            "TESTING": True,
            "LIVE_PREDICTIONS_ENABLED": False,
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "RATELIMIT_ENABLED": True,
        }
    )
    if forum.name not in application.blueprints:
        application.register_blueprint(forum)
    client = application.test_client()
    create_user(application, "RateLimitedReader")
    login_as(client, "RateLimitedReader")

    responses = [
        client.post(
            "/forum/posts",
            data={"subject": "", "body": f"invalid attempt {index}"},
            headers={"Accept": "application/json"},
        )
        for index in range(21)
    ]
    limited = responses[-1]
    assert limited.status_code == 429
    assert "Retry-After" in limited.headers
    payload = limited.get_json()
    assert payload["error"] == "too_many_requests"


def test_database_connectivity_error_returns_controlled_json_503(
    app: Flask,
) -> None:
    """A request-time database outage does not leak SQLAlchemy internals."""

    @app.get("/_test/database-down-json")
    def database_down_json():
        raise OperationalError("SELECT 1", {}, RuntimeError("database down"))

    response = app.test_client().get(
        "/_test/database-down-json",
        headers={"Accept": "application/json"},
    )

    assert response.status_code == 503
    assert response.headers["Retry-After"] == "5"
    assert response.get_json() == {
        "error": "service_unavailable",
        "message": "A required database dependency is unavailable.",
    }


def test_database_connectivity_error_returns_controlled_html_503(
    app: Flask,
) -> None:
    """Browser clients get the shared Hebrew outage page."""

    @app.get("/_test/database-down-html")
    def database_down_html():
        raise OperationalError("SELECT 1", {}, RuntimeError("database down"))

    response = app.test_client().get("/_test/database-down-html")
    html = response.get_data(as_text=True)

    assert response.status_code == 503
    assert response.headers["Retry-After"] == "5"
    assert "השירות אינו זמין" in html
    assert "OperationalError" not in html
