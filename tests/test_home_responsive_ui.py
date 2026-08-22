"""Home-page authentication and responsive-style regression coverage."""

from __future__ import annotations

from pathlib import Path

from flask import Flask
from flask.testing import FlaskClient

from .helpers import create_user, login_as


PROJECT_ROOT = Path(__file__).resolve().parents[1]
STYLE_PATH = (
    PROJECT_ROOT
    / "stockvision_landing"
    / "web"
    / "website"
    / "static"
    / "css"
    / "style.css"
)


def test_registration_cta_is_hidden_after_user_logs_in(
    app: Flask,
    client: FlaskClient,
) -> None:
    """Keep the registration CTA for visitors but remove it for members.

    :param app: Isolated Flask application used to create a member.
    :param client: Client used before and after authentication.
    :return: Nothing. Assertions compare anonymous and logged-in home HTML.
    """
    anonymous_html = client.get("/").get_data(as_text=True)
    assert "התחילו עכשיו - זה בחינם" in anonymous_html

    create_user(app, "HomeMember")
    login_as(client, "HomeMember")
    member_html = client.get("/").get_data(as_text=True)

    assert "התחילו עכשיו - זה בחינם" not in member_html
    assert "למד עוד" in member_html


def test_unique_features_heading_has_explicit_prominent_size() -> None:
    """Protect the corrected visual size of the unique-features kicker.

    :return: Nothing. CSS assertions prevent the heading-size regression.
    """
    css = STYLE_PATH.read_text(encoding="utf-8")

    assert ".features-section .section-kicker" in css
    assert "font-size: clamp(1.25rem, 2vw, 1.65rem);" in css


def test_site_declares_mobile_viewport_and_responsive_breakpoints(
    client: FlaskClient,
) -> None:
    """Retain the viewport declaration and desktop/tablet/mobile layouts.

    :param client: Flask test client used to render the shared base template.
    :return: Nothing. Assertions verify responsive HTML and CSS foundations.
    """
    html = client.get("/").get_data(as_text=True)
    css = STYLE_PATH.read_text(encoding="utf-8")

    assert 'name="viewport" content="width=device-width, initial-scale=1"' in html
    assert "@media (max-width: 1180px)" in css
    assert "@media (max-width: 860px)" in css
    assert "@media (max-width: 700px)" in css
    assert "@media (max-width: 560px)" in css
