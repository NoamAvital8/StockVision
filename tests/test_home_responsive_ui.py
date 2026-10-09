"""Home-page authentication and responsive-style regression coverage."""

from __future__ import annotations

import re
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
TEMPLATE_ROOT = (
    PROJECT_ROOT / "stockvision_landing" / "web" / "website" / "templates"
)


def _primary_nav_html(html: str) -> str:
    """Return the shared header navigation markup from a rendered page."""
    match = re.search(r"<nav\b.*?</nav>", html, flags=re.DOTALL)
    assert match is not None
    return match.group(0)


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


def test_requested_interface_copy_is_removed_or_replaced() -> None:
    """Keep removed explanatory copy out of the submitted interface."""
    home = (TEMPLATE_ROOT / "home.html").read_text(encoding="utf-8")
    stocks = (TEMPLATE_ROOT / "stocks.html").read_text(encoding="utf-8")
    chat = (TEMPLATE_ROOT / "chat" / "index.html").read_text(encoding="utf-8")

    assert "כל בקשה נספרת פעם אחת לכל משתמש" not in stocks
    assert "במחשב: Enter לשליחה" not in chat
    assert "שיחות אישיות הנשמרות ונגישות רק למשתתפי השיחה" not in chat
    assert "מודל שמור" not in home
    assert "מחירי סגירה אמיתיים" not in home
    assert "נתוני סגירה" in home


def test_signed_out_navigation_only_shows_centered_home_tab(
    client: FlaskClient,
) -> None:
    """Keep anonymous center navigation limited to the public home anchor."""
    nav_html = _primary_nav_html(client.get("/").get_data(as_text=True))
    css = STYLE_PATH.read_text(encoding="utf-8")

    assert "דף הבית" in nav_html
    assert "nav-links-public" in nav_html
    assert "nav-actions-public" in nav_html
    assert "התחברות" in nav_html
    assert "הרשמה" in nav_html
    assert ".nav-links-public" in css
    assert ".nav-actions-public" in css
    assert "left: 50%;" in css
    assert "transform: translateX(-50%);" in css
    for hidden_label in (
        "מניות",
        "חדשות",
        "פורום",
        "איך זה עובד",
    ):
        assert hidden_label not in nav_html
    assert "nav-menu-toggle" not in nav_html


def test_signed_in_navigation_uses_hamburger_menu(
    app: Flask,
    client: FlaskClient,
) -> None:
    """Keep authenticated navigation behind the hamburger menu."""
    create_user(app, "HamburgerMember")
    login_as(client, "HamburgerMember")
    nav_html = _primary_nav_html(client.get("/").get_data(as_text=True))

    assert 'class="nav-menu"' in nav_html
    assert "nav-menu-toggle" in nav_html
    assert 'class="nav-links' not in nav_html
    for menu_label in (
        "דף הבית",
        "מניות",
        "חדשות",
        "פורום",
        "צ׳אט",
        "המניות שלי",
        "ההתראות והפניות שלי",
        "החשבון ו-API",
        "דווח על באג",
        "התנתק",
    ):
        assert menu_label in nav_html
    assert "שלום, HamburgerMember" not in nav_html


def test_unique_features_heading_has_explicit_prominent_size() -> None:
    """Protect the corrected visual size of the unique-features kicker.

    :return: Nothing. CSS assertions prevent the heading-size regression.
    """
    css = STYLE_PATH.read_text(encoding="utf-8")

    assert ".features-section .section-kicker" in css
    assert "font-size: clamp(1.25rem, 2vw, 1.65rem);" in css


def test_hero_kicker_is_larger_and_kept_on_one_line() -> None:
    """Protect the improved hero-kicker size and single-line layout.

    :return: Nothing. CSS assertions prevent size and wrapping regressions.
    """
    css = STYLE_PATH.read_text(encoding="utf-8")

    assert ".hero-copy > .section-kicker" in css
    assert "font-size: clamp(1.15rem, 1.6vw, 1.4rem);" in css
    assert "white-space: nowrap;" in css


def test_home_actions_are_centered_and_hamburger_menu_is_styled(
    app: Flask,
    client: FlaskClient,
) -> None:
    """Keep the home CTA row centered and the authenticated menu polished.

    :param app: Isolated Flask application used to create a signed-in member.
    :param client: Client used to render authenticated navigation and home HTML.
    :return: Nothing. Assertions protect the requested layout rules.
    """
    create_user(app, "LayoutMember")
    login_as(client, "LayoutMember")

    html = client.get("/").get_data(as_text=True)
    css = STYLE_PATH.read_text(encoding="utf-8")

    assert 'class="nav-menu"' in html
    assert ".nav-menu-toggle" in css
    assert ".nav-menu-panel" in css
    assert ".nav-menu-panel > a.nav-delete-account" in css
    assert "color: #ff6b7a;" in css
    assert "width: min(330px, calc(100vw - 32px));" in css
    assert "grid-template-columns: auto minmax(0, 1fr) auto;" in css
    assert "max-width: 1760px;" in css
    assert "flex-wrap: nowrap;" in css
    assert ".hero-actions" in css
    assert "justify-content: center;" in css


def test_hamburger_menu_stays_scrollable_at_short_viewport_heights(
    app: Flask,
    client: FlaskClient,
) -> None:
    """Keep every authenticated navigation action reachable at any zoom.

    Args:
        app: Isolated Flask application used to create a signed-in member.
        client: Flask client used to render authenticated navigation.

    Returns:
        None. Assertions guard keyboard, touch, and visible-scrollbar support.
    """
    create_user(app, "ScrollableMenuMember")
    login_as(client, "ScrollableMenuMember")

    html = client.get("/").get_data(as_text=True)
    css = STYLE_PATH.read_text(encoding="utf-8")

    assert 'class="nav-menu-panel" tabindex="0"' in html
    assert 'aria-label="אפשרויות ניווט למשתמש"' in html
    assert "max-height: calc(100vh - 94px);" in css
    assert "max-height: calc(100dvh - 94px);" in css
    assert "overflow-y: auto;" in css
    assert "overscroll-behavior: contain;" in css
    assert "scrollbar-gutter: stable;" in css
    assert "scrollbar-width: thin;" in css
    assert "touch-action: pan-y;" in css
    assert ".nav-menu-panel::-webkit-scrollbar-thumb" in css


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
