"""HTTP tests for stock-rule creation and browser subscription ownership."""

from __future__ import annotations

import pytest

from website import db
from website.models import (
    BuySignalSubscription,
    ManagedSymbol,
    PushSubscription,
    StockNotification,
    User,
    Watchlist,
)
from website.notification_routes import notifications
from website.services import notification_service as service

from .helpers import create_user, login_as


@pytest.fixture
def notification_app(app):
    app.config["VAPID_PUBLIC_KEY"] = "public-test-key"
    app.config["VAPID_PRIVATE_KEY"] = "private-test-key"
    app.config["VAPID_CLAIMS_SUBJECT"] = "mailto:test@example.test"
    if "notifications" not in app.blueprints:
        app.register_blueprint(notifications)
    return app


@pytest.fixture
def notification_client(notification_app):
    return notification_app.test_client()


def activate(notification_app, symbol: str = "AAPL") -> None:
    with notification_app.app_context():
        managed = db.session.get(ManagedSymbol, symbol)
        if managed is None:
            db.session.add(ManagedSymbol(symbol=symbol, is_active=True))
        else:
            managed.is_active = True
        db.session.commit()


def test_notification_form_requires_authentication(notification_client) -> None:
    response = notification_client.get("/notifications/stocks/AAPL/new")
    assert response.status_code == 302
    assert "/login" in response.headers["Location"]


def test_notifications_overview_requires_authentication(notification_client) -> None:
    """The consolidated list requires login, same as any per-stock rule."""
    response = notification_client.get("/notifications")
    assert response.status_code == 302
    assert "/login" in response.headers["Location"]


def test_notifications_overview_lists_rules_across_every_stock(
    notification_app,
    notification_client,
) -> None:
    """Before this route existed, seeing "my notifications" meant visiting
    each stock's own page individually - there was no single place a user
    could see everything they had configured. This proves rules on two
    different stocks both show up together in one response, and that
    another user's rule never leaks into the list.
    """
    owner = create_user(notification_app, "OverviewOwner")
    create_user(notification_app, "OverviewOther")
    activate(notification_app, "AAPL")
    activate(notification_app, "MSFT")
    login_as(notification_client, "OverviewOwner")

    notification_client.post(
        "/notifications/stocks/AAPL/new",
        data={
            "condition_type": "price_above",
            "target_price": "150.50",
            "delivery_channel": "email",
        },
    )
    notification_client.post(
        "/notifications/stocks/MSFT/new",
        data={
            "condition_type": "price_below",
            "target_price": "300",
            "delivery_channel": "email",
        },
    )
    with notification_app.app_context():
        other = User.query.filter_by(username="OverviewOther").one()
        service.create_stock_notification(
            other.id, "AAPL", "999", "price_above", "email"
        )

    response = notification_client.get("/notifications")
    html = response.get_data(as_text=True)

    assert response.status_code == 200
    assert "AAPL" in html
    assert "MSFT" in html
    assert "150.50" in html
    assert "300.00" in html
    assert "999.00" not in html
    with notification_app.app_context():
        assert (
            StockNotification.query.filter_by(user_id=owner.id).count() == 2
        )


def test_notifications_overview_exposes_push_setup_before_subscription(
    notification_app,
    notification_client,
) -> None:
    """Users can opt into Web Push without first opening a stock rule page."""
    create_user(notification_app, "OverviewPushSetup")
    login_as(notification_client, "OverviewPushSetup")

    response = notification_client.get("/notifications")
    html = response.get_data(as_text=True)

    assert response.status_code == 200
    assert "data-enable-web-push" in html
    assert "data-vapid-public-key" in html
    assert "notification_push.js" in html
    assert "service_worker_registration.js" in html


def test_user_can_follow_and_unfollow_all_stock_buy_signals(
    notification_app,
    notification_client,
) -> None:
    user = create_user(notification_app, "FollowAllRoute")
    login_as(notification_client, "FollowAllRoute")

    initial = notification_client.get("/notifications").get_data(as_text=True)
    followed = notification_client.post(
        "/notifications/buy-signals/follow-all"
    )
    enabled = notification_client.get("/notifications").get_data(as_text=True)
    unfollowed = notification_client.post(
        "/notifications/buy-signals/unfollow-all"
    )

    assert "עקוב אחרי כל המניות" in initial
    assert followed.status_code == 302
    assert "הפסק לעקוב אחרי כל המניות" in enabled
    assert unfollowed.status_code == 302
    with notification_app.app_context():
        assert db.session.get(BuySignalSubscription, user.id) is None


@pytest.mark.parametrize(
    "path",
    (
        "/notifications/buy-signals/follow-all",
        "/notifications/buy-signals/unfollow-all",
    ),
)
def test_follow_all_stock_routes_require_authentication(
    notification_client,
    path: str,
) -> None:
    response = notification_client.post(path)

    assert response.status_code == 302
    assert "/login" in response.headers["Location"]


def test_form_allows_active_stock_outside_watchlist_and_uses_hebrew_price_labels(
    notification_app,
    notification_client,
) -> None:
    user = create_user(notification_app, "RouteOwner")
    activate(notification_app)
    login_as(notification_client, "RouteOwner")

    response = notification_client.get("/notifications/stocks/aapl/new")
    html = response.get_data(as_text=True)

    assert response.status_code == 200
    assert "המחיר עולה מעל ל-" in html
    assert "המחיר יורד מתחת ל-" in html
    assert 'value="price_above"' in html
    assert 'value="price_below"' in html
    assert "buy_signal" not in html
    assert "wait_signal" not in html
    assert 'name="delivery_channel" value="email"' in html
    assert 'name="delivery_channel" value="web_push"' not in html
    with notification_app.app_context():
        assert Watchlist.query.filter_by(user_id=user.id).count() == 0


def test_email_rule_post_persists_and_duplicate_direction_returns_conflict(
    notification_app,
    notification_client,
) -> None:
    user = create_user(notification_app, "RouteCreate")
    activate(notification_app)
    login_as(notification_client, "RouteCreate")
    form = {
        "condition_type": "price_above",
        "target_price": "200.25",
        "delivery_channel": "email",
    }

    created = notification_client.post("/notifications/stocks/AAPL/new", data=form)
    duplicate = notification_client.post(
        "/notifications/stocks/AAPL/new",
        data={**form, "target_price": "300"},
    )

    assert created.status_code == 302
    assert duplicate.status_code == 409
    with notification_app.app_context():
        rule = StockNotification.query.filter_by(user_id=user.id).one()
        assert str(rule.target_price) == "200.2500"


def test_target_price_with_more_than_two_decimals_is_rejected_at_the_route(
    notification_app,
    notification_client,
) -> None:
    """Submitting a price with more than two digits after the decimal
    point through the real form is rejected (400) and creates no rule,
    instead of silently rounding it to whatever the user did not type.
    """
    create_user(notification_app, "RoutePrecision")
    activate(notification_app)
    login_as(notification_client, "RoutePrecision")

    response = notification_client.post(
        "/notifications/stocks/AAPL/new",
        data={
            "condition_type": "price_above",
            "target_price": "200.123456",
            "delivery_channel": "email",
        },
    )

    assert response.status_code == 400
    with notification_app.app_context():
        assert StockNotification.query.count() == 0


def test_web_channel_is_rejected_until_push_endpoint_is_registered(
    notification_app,
    notification_client,
) -> None:
    user = create_user(notification_app, "RoutePush")
    activate(notification_app)
    login_as(notification_client, "RoutePush")
    form = {
        "condition_type": "price_above",
        "target_price": "200",
        "delivery_channel": "web_push",
    }

    unavailable = notification_client.post(
        "/notifications/stocks/AAPL/new", data=form
    )
    registered = notification_client.post(
        "/api/notifications/push-subscriptions",
        json={
            "subscription": {
                "endpoint": "https://push.example.test/route-phone",
                "keys": {"p256dh": "p" * 64, "auth": "a" * 24},
            }
        },
    )
    created = notification_client.post("/notifications/stocks/AAPL/new", data=form)
    enabled_form = notification_client.get("/notifications/stocks/AAPL/new")

    assert unavailable.status_code == 422
    assert registered.status_code == 201
    assert created.status_code == 302
    assert 'name="delivery_channel" value="web_push"' in enabled_form.get_data(
        as_text=True
    )
    with notification_app.app_context():
        assert PushSubscription.query.filter_by(user_id=user.id, revoked_at=None).count() == 1
        assert StockNotification.query.one().delivery_channel == "web_push"


def test_inactive_stock_rule_route_is_not_available(
    notification_app,
    notification_client,
) -> None:
    create_user(notification_app, "RouteInactive")
    with notification_app.app_context():
        managed = db.session.get(ManagedSymbol, "AAPL")
        if managed is None:
            db.session.add(ManagedSymbol(symbol="AAPL", is_active=False))
        else:
            managed.is_active = False
        db.session.commit()
    login_as(notification_client, "RouteInactive")

    assert notification_client.get("/notifications/stocks/AAPL/new").status_code == 404
    assert notification_client.post(
        "/notifications/stocks/AAPL/new",
        data={
            "condition_type": "price_above",
            "target_price": "200",
            "delivery_channel": "email",
        },
    ).status_code == 404


def test_user_cannot_delete_another_users_rule(
    notification_app,
    notification_client,
) -> None:
    owner = create_user(notification_app, "DeleteOwner")
    create_user(notification_app, "DeleteAttacker")
    activate(notification_app)
    with notification_app.app_context():
        rule = StockNotification(
            user_id=owner.id,
            stock_symbol="AAPL",
            target_price=200,
            condition_type="price_above",
            delivery_channel="email",
        )
        db.session.add(rule)
        db.session.commit()
        rule_id = rule.id
    login_as(notification_client, "DeleteAttacker")

    response = notification_client.post(
        f"/notifications/stocks/{rule_id}/delete"
    )
    assert response.status_code == 404
    with notification_app.app_context():
        assert db.session.get(StockNotification, rule_id) is not None


def test_push_subscription_endpoint_validates_https_and_can_be_revoked(
    notification_app,
    notification_client,
) -> None:
    user = create_user(notification_app, "RevokePush")
    login_as(notification_client, "RevokePush")
    invalid = notification_client.post(
        "/api/notifications/push-subscriptions",
        json={
            "endpoint": "http://push.example.test/not-secure",
            "keys": {"p256dh": "p" * 64, "auth": "a" * 24},
        },
    )
    endpoint = "https://push.example.test/revoke-me"
    registered = notification_client.post(
        "/api/notifications/push-subscriptions",
        json={
            "endpoint": endpoint,
            "keys": {"p256dh": "p" * 64, "auth": "a" * 24},
        },
    )
    revoked = notification_client.delete(
        "/api/notifications/push-subscriptions",
        json={"endpoint": endpoint},
    )

    assert invalid.status_code == 400
    assert registered.status_code == 201
    assert revoked.status_code == 200
    with notification_app.app_context():
        subscription = PushSubscription.query.filter_by(user_id=user.id).one()
        assert subscription.revoked_at is not None


def test_root_scoped_service_worker_is_served_with_safe_headers(
    notification_client,
) -> None:
    response = notification_client.get("/service-worker.js")
    assert response.status_code == 200
    assert response.headers["Service-Worker-Allowed"] == "/"
    assert response.headers["Cache-Control"] == "no-cache"
    assert b"showNotification" in response.data
    assert b'self.skipWaiting()' in response.data
    assert b'self.clients.claim()' in response.data
    assert b'icon: "/static/images/app-icon-192.png"' in response.data
    assert b'badge: "/static/images/notification-badge-96.png"' in response.data

    badge = notification_client.get("/static/images/notification-badge-96.png")
    assert badge.status_code == 200
    assert badge.mimetype == "image/png"

    registration = notification_client.get(
        "/static/js/service_worker_registration.js"
    )
    assert registration.status_code == 200
    assert b'navigator.serviceWorker.register' in registration.data
    assert b'updateViaCache: "none"' in registration.data
    assert b"registration.update()" in registration.data

    manifest = notification_client.get("/manifest.webmanifest")
    assert manifest.status_code == 200
    assert manifest.mimetype == "application/manifest+json"
    assert manifest.get_json()["display"] == "standalone"
