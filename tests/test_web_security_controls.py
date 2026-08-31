from __future__ import annotations

import ast
import re
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from flask import Flask
from flask.testing import FlaskClient
from pytest import MonkeyPatch

from website import create_app, ip_rate_limit_key
from website import auth as auth_module
from website.models import BugReport, User
from website.services import report_service

from .helpers import DEFAULT_PASSWORD, create_user, email_for, login_as, registration_data


def security_test_app(**overrides: object) -> Flask:
    """Create an isolated app with explicit security-control configuration."""
    config: dict[str, object] = {
        "TESTING": True,
        "SECRET_KEY": "security-control-test-secret",
        "LIVE_PREDICTIONS_ENABLED": False,
        "SQLALCHEMY_DATABASE_URI": "sqlite://",
        "RATELIMIT_STORAGE_URI": "memory://",
        "RATELIMIT_KEY_PREFIX": f"test-{uuid.uuid4().hex}",
    }
    config.update(overrides)
    return create_app(config)


@pytest.fixture
def csrf_app() -> Iterator[Flask]:
    """Create an app with CSRF enabled and rate limiting disabled."""
    yield security_test_app(
        WTF_CSRF_ENABLED=True,
        RATELIMIT_ENABLED=False,
    )


@pytest.fixture
def rate_limited_app() -> Iterator[Flask]:
    """Create an app with rate limiting enabled and CSRF disabled."""
    yield security_test_app(
        WTF_CSRF_ENABLED=False,
        RATELIMIT_ENABLED=True,
    )


def csrf_token_from(html: str) -> str:
    """Extract the signed CSRF token rendered in one HTML form."""
    match = re.search(r'name="csrf_token" value="([^"]+)"', html)
    assert match is not None
    return match.group(1)


def test_every_post_form_renders_a_csrf_token() -> None:
    """Every state-changing HTML form includes the signed CSRF field."""
    template_root = (
        Path(__file__).resolve().parents[1]
        / "stockvision_landing"
        / "web"
        / "website"
        / "templates"
    )
    post_form_count = 0

    for template_path in template_root.rglob("*.html"):
        html = template_path.read_text(encoding="utf-8")
        forms = re.findall(r"<form\b.*?</form>", html, flags=re.IGNORECASE | re.DOTALL)
        for form in forms:
            if not re.search(r'method="post"', form, flags=re.IGNORECASE):
                continue
            post_form_count += 1
            assert 'name="csrf_token"' in form, template_path.name

    assert post_form_count >= 18


def test_post_without_csrf_token_returns_bad_request(csrf_app: Flask) -> None:
    """A state-changing request without a CSRF token returns HTTP 400."""
    client = csrf_app.test_client()

    response = client.post("/register", data=registration_data("Alice"))

    assert response.status_code == 400
    with csrf_app.app_context():
        assert User.query.count() == 0


def test_valid_csrf_token_allows_registration(csrf_app: Flask) -> None:
    """A token from the same browser session permits the protected POST."""
    client = csrf_app.test_client()
    token = csrf_token_from(client.get("/register").get_data(as_text=True))
    form = registration_data("Alice")
    form["csrf_token"] = token

    response = client.post("/register", data=form)

    assert response.status_code == 302
    with csrf_app.app_context():
        assert User.query.filter_by(email=email_for("Alice")).one()


def test_csrf_token_from_another_session_is_rejected(csrf_app: Flask) -> None:
    """A signed token copied from a different browser session returns HTTP 400."""
    first_client = csrf_app.test_client()
    second_client = csrf_app.test_client()
    stolen_token = csrf_token_from(
        first_client.get("/register").get_data(as_text=True)
    )
    form = registration_data("Alice")
    form["csrf_token"] = stolen_token

    response = second_client.post("/register", data=form)

    assert response.status_code == 400


def test_logout_requires_post_and_valid_csrf_token(csrf_app: Flask) -> None:
    """Logout rejects GET and tokenless POST but accepts a session-bound token."""
    client = csrf_app.test_client()
    register_token = csrf_token_from(
        client.get("/register").get_data(as_text=True)
    )
    form = registration_data("Alice")
    form["csrf_token"] = register_token
    assert client.post("/register", data=form).status_code == 302

    assert client.get("/logout").status_code == 405
    assert client.post("/logout").status_code == 400

    logout_token = csrf_token_from(client.get("/").get_data(as_text=True))
    assert client.post(
        "/logout",
        data={"csrf_token": logout_token},
    ).status_code == 302
    assert client.get("/dashboard").status_code == 302


def test_login_rate_limit_returns_too_many_requests(
    rate_limited_app: Flask,
) -> None:
    """The sixth failed login from one IP within a minute returns HTTP 429."""
    create_user(rate_limited_app, "Alice")
    client = rate_limited_app.test_client()
    form = {"email": email_for("Alice"), "password": "wrong-password"}

    first_responses = [client.post("/login", data=form) for _ in range(5)]
    limited_response = client.post("/login", data=form)

    assert [response.status_code for response in first_responses] == [401] * 5
    assert limited_response.status_code == 429
    assert "Retry-After" in limited_response.headers


def test_registration_rate_limit_returns_too_many_requests(
    rate_limited_app: Flask,
) -> None:
    """The fourth registration attempt from one IP within an hour returns HTTP 429."""
    client = rate_limited_app.test_client()
    invalid_form = registration_data("Alice")
    invalid_form["confirm_password"] = "different-password"

    first_responses = [
        client.post("/register", data=invalid_form)
        for _ in range(3)
    ]
    limited_response = client.post("/register", data=invalid_form)

    assert [response.status_code for response in first_responses] == [400] * 3
    assert limited_response.status_code == 429


def test_application_user_limit_covers_routes_without_local_decorators() -> None:
    """Every authenticated request shares the configured account ceiling."""
    application = security_test_app(
        WTF_CSRF_ENABLED=False,
        RATELIMIT_ENABLED=True,
        GLOBAL_USER_RATE_LIMIT="3 per minute",
        GLOBAL_USER_HOURLY_RATE_LIMIT="1000 per hour",
        GLOBAL_IP_RATE_LIMIT="1000 per minute",
        GLOBAL_IP_HOURLY_RATE_LIMIT="10000 per hour",
    )
    create_user(application, "GlobalUserLimit")
    client = application.test_client()
    login_as(client, "GlobalUserLimit")

    responses = [client.get("/account") for _ in range(4)]

    assert [response.status_code for response in responses[:3]] == [200] * 3
    assert responses[3].status_code == 429
    assert "Retry-After" in responses[3].headers


def test_application_ip_limit_aggregates_authenticated_accounts() -> None:
    """The global IP ceiling cannot be bypassed by rotating user accounts."""
    application = security_test_app(
        WTF_CSRF_ENABLED=False,
        RATELIMIT_ENABLED=True,
        GLOBAL_USER_RATE_LIMIT="1000 per minute",
        GLOBAL_USER_HOURLY_RATE_LIMIT="10000 per hour",
        GLOBAL_IP_RATE_LIMIT="3 per minute",
        GLOBAL_IP_HOURLY_RATE_LIMIT="10000 per hour",
    )
    first = application.test_client()
    second = application.test_client()
    create_user(application, "GlobalIpFirst")
    create_user(application, "GlobalIpSecond")
    login_as(first, "GlobalIpFirst")
    login_as(second, "GlobalIpSecond")
    shared_address = {"REMOTE_ADDR": "203.0.113.88"}

    responses = [
        first.get("/account", environ_overrides=shared_address),
        second.get("/account", environ_overrides=shared_address),
        first.get("/account", environ_overrides=shared_address),
        second.get("/account", environ_overrides=shared_address),
    ]

    assert [response.status_code for response in responses[:3]] == [200] * 3
    assert responses[3].status_code == 429


def test_infrastructure_routes_do_not_consume_application_request_budgets() -> None:
    """Static assets and health probes remain available during traffic spikes."""
    application = security_test_app(
        RATELIMIT_ENABLED=True,
        GLOBAL_USER_RATE_LIMIT="1 per minute",
        GLOBAL_USER_HOURLY_RATE_LIMIT="1000 per hour",
        GLOBAL_IP_RATE_LIMIT="1 per minute",
        GLOBAL_IP_HOURLY_RATE_LIMIT="1000 per hour",
    )
    client = application.test_client()

    responses = [
        client.get("/static/js/chat.js"),
        client.get("/service-worker.js"),
        client.get("/manifest.webmanifest"),
        client.get("/health/live"),
    ]

    assert [response.status_code for response in responses] == [200] * 4


def test_login_identity_limit_survives_client_ip_rotation() -> None:
    """Rotating source addresses cannot brute-force one submitted email."""
    application = security_test_app(
        WTF_CSRF_ENABLED=False,
        RATELIMIT_ENABLED=True,
    )
    create_user(application, "IdentityLogin")
    client = application.test_client()
    form = {
        "email": email_for("IdentityLogin"),
        "password": "wrong-password",
    }

    responses = [
        client.post(
            "/login",
            data=form,
            environ_overrides={"REMOTE_ADDR": f"203.0.113.{index}"},
        )
        for index in range(1, 12)
    ]

    assert [response.status_code for response in responses[:10]] == [401] * 10
    assert responses[10].status_code == 429


def test_registration_email_limit_survives_client_ip_rotation() -> None:
    """Different usernames cannot bypass one email's registration limit."""
    application = security_test_app(
        WTF_CSRF_ENABLED=False,
        RATELIMIT_ENABLED=True,
    )
    client = application.test_client()
    responses = []
    for index in range(1, 8):
        form = registration_data(f"EmailTarget{index}")
        form["email"] = "same-target@example.test"
        form["confirm_password"] = "different-password"
        responses.append(
            client.post(
                "/register",
                data=form,
                environ_overrides={"REMOTE_ADDR": f"198.51.100.{index}"},
            )
        )

    assert [response.status_code for response in responses[:6]] == [400] * 6
    assert responses[6].status_code == 429


def test_registration_username_limit_survives_client_ip_rotation() -> None:
    """Different emails cannot bypass one username's registration limit."""
    application = security_test_app(
        WTF_CSRF_ENABLED=False,
        RATELIMIT_ENABLED=True,
    )
    client = application.test_client()
    responses = []
    for index in range(1, 8):
        form = registration_data("SameUsername")
        form["email"] = f"different-{index}@example.test"
        form["confirm_password"] = "different-password"
        responses.append(
            client.post(
                "/register",
                data=form,
                environ_overrides={"REMOTE_ADDR": f"192.0.2.{index}"},
            )
        )

    assert [response.status_code for response in responses[:6]] == [400] * 6
    assert responses[6].status_code == 429


def test_recovery_email_limit_survives_client_ip_rotation() -> None:
    """One recovery target is independently bounded across source IPs."""
    application = security_test_app(
        WTF_CSRF_ENABLED=False,
        RATELIMIT_ENABLED=True,
        SMTP_HOST="smtp.example.test",
        SMTP_USERNAME="mailer@example.test",
        SMTP_PASSWORD="test-only-password",
        SMTP_FROM_EMAIL="mailer@example.test",
    )
    client = application.test_client()
    responses = [
        client.post(
            "/forgot-password",
            data={"email": "same-recovery-target@example.test"},
            environ_overrides={"REMOTE_ADDR": f"203.0.113.{index}"},
        )
        for index in range(1, 12)
    ]

    assert [response.status_code for response in responses[:10]] == [200] * 10
    assert responses[10].status_code == 429


def test_submitted_identity_keys_are_normalized_and_do_not_expose_pii() -> None:
    """Limiter keys contain an HMAC rather than submitted account text."""
    application = security_test_app(RATELIMIT_ENABLED=False)

    with application.test_request_context(
        "/login",
        method="POST",
        data={"email": " Visible.Person@Example.Test "},
    ):
        first_key = auth_module._login_email_rate_limit_key()
    with application.test_request_context(
        "/login",
        method="POST",
        data={"email": "visible.person@example.test"},
    ):
        normalized_key = auth_module._login_email_rate_limit_key()

    assert first_key == normalized_key
    assert "visible.person" not in first_key.casefold()
    assert "example.test" not in first_key.casefold()
    assert re.fullmatch(r"auth-login-email:[0-9a-f]{64}", first_key)


def _install_client_ip_probe(application: Flask) -> None:
    """Register a test-only endpoint that exposes the selected limiter key."""

    @application.get("/_test/client-ip")
    def client_ip_probe() -> str:
        return ip_rate_limit_key()


def test_forwarded_for_is_ignored_without_a_trusted_proxy_policy() -> None:
    """A direct client cannot spoof its limiter identity with a header."""
    application = security_test_app(
        RATELIMIT_ENABLED=False,
        TRUSTED_PROXY_HOPS=0,
    )
    _install_client_ip_probe(application)

    response = application.test_client().get(
        "/_test/client-ip",
        headers={"X-Forwarded-For": "198.51.100.7"},
        environ_overrides={"REMOTE_ADDR": "10.0.0.4"},
    )

    assert response.get_data(as_text=True) == "ip:10.0.0.4"


def test_exact_trusted_proxy_hop_count_selects_the_expected_address() -> None:
    """Opt-in proxy handling trusts exactly the configured rightmost hops."""
    one_hop_app = security_test_app(
        RATELIMIT_ENABLED=False,
        TRUSTED_PROXY_HOPS=1,
    )
    two_hop_app = security_test_app(
        RATELIMIT_ENABLED=False,
        TRUSTED_PROXY_HOPS=2,
    )
    _install_client_ip_probe(one_hop_app)
    _install_client_ip_probe(two_hop_app)
    request_options = {
        "headers": {
            "X-Forwarded-For": "198.51.100.7, 192.0.2.9",
        },
        "environ_overrides": {"REMOTE_ADDR": "10.0.0.4"},
    }

    one_hop = one_hop_app.test_client().get(
        "/_test/client-ip",
        **request_options,
    )
    two_hop = two_hop_app.test_client().get(
        "/_test/client-ip",
        **request_options,
    )

    assert one_hop.get_data(as_text=True) == "ip:192.0.2.9"
    assert two_hop.get_data(as_text=True) == "ip:198.51.100.7"


@pytest.mark.parametrize("invalid_hops", [-1, 11, 1.5, True, "one"])
def test_invalid_trusted_proxy_hop_configuration_is_rejected(
    invalid_hops: object,
) -> None:
    """Malformed or unsafe proxy-hop settings stop application startup."""
    with pytest.raises(ValueError, match="TRUSTED_PROXY_HOPS"):
        security_test_app(TRUSTED_PROXY_HOPS=invalid_hops)


def test_bug_report_rate_limit_is_per_authenticated_user(
    rate_limited_app: Flask,
    monkeypatch: MonkeyPatch,
) -> None:
    """A user cannot rotate IPs, while another user keeps an allowance."""
    create_user(rate_limited_app, "Alice")
    create_user(rate_limited_app, "Bob")
    alice_client = rate_limited_app.test_client()
    bob_client = rate_limited_app.test_client()
    login_as(alice_client, "Alice")
    login_as(bob_client, "Bob")

    def successful_delivery(
        user: object,
        description: str,
        page_url: str,
        user_agent: str,
    ) -> None:
        return None

    monkeypatch.setattr(report_service, "send_bug_report", successful_delivery)

    alice_responses = [
        alice_client.post(
            "/reports/bug",
            data={
                "description": "A repeated but separately keyed report.",
                "idempotency_key": f"{index:064x}",
            },
            environ_overrides={"REMOTE_ADDR": f"198.51.100.{index + 1}"},
        )
        for index in range(3)
    ]
    alice_limited = alice_client.post(
        "/reports/bug",
        data={
            "description": "This report exceeds Alice's allowance.",
            "idempotency_key": f"{99:064x}",
        },
        environ_overrides={"REMOTE_ADDR": "198.51.100.4"},
    )
    bob_response = bob_client.post(
        "/reports/bug",
        data={
            "description": "Bob still has an independent allowance.",
            "idempotency_key": f"{100:064x}",
        },
        environ_overrides={"REMOTE_ADDR": "198.51.100.4"},
    )

    assert [response.status_code for response in alice_responses] == [302] * 3
    assert alice_limited.status_code == 429
    assert bob_response.status_code == 302
    with rate_limited_app.app_context():
        assert BugReport.query.count() == 4


def test_bug_report_ip_limit_aggregates_multiple_authenticated_users(
    rate_limited_app: Flask,
    monkeypatch: MonkeyPatch,
) -> None:
    """Many accounts on one IP cannot bypass the broader network cap."""

    def successful_delivery(
        user: object,
        description: str,
        page_url: str,
        user_agent: str,
    ) -> None:
        return None

    monkeypatch.setattr(report_service, "send_bug_report", successful_delivery)
    clients: list[FlaskClient] = []
    for user_index in range(7):
        name = f"SharedIpUser{user_index}"
        create_user(rate_limited_app, name)
        user_client = rate_limited_app.test_client()
        login_response = user_client.post(
            "/login",
            data={"email": email_for(name), "password": DEFAULT_PASSWORD},
            environ_overrides={
                "REMOTE_ADDR": f"192.0.2.{user_index + 1}",
            },
        )
        assert login_response.status_code == 302
        clients.append(user_client)

    responses = []
    request_index = 0
    for user_client in clients:
        for _ in range(3):
            responses.append(
                user_client.post(
                    "/reports/bug",
                    data={
                        "description": "A shared-address aggregate request.",
                        "idempotency_key": f"{request_index:064x}",
                    },
                    environ_overrides={"REMOTE_ADDR": "203.0.113.200"},
                )
            )
            request_index += 1

    assert [response.status_code for response in responses[:20]] == [302] * 20
    assert responses[20].status_code == 429
    with rate_limited_app.app_context():
        assert BugReport.query.count() == 20


@pytest.mark.parametrize(
    ("module_name", "function_name"),
    [
        ("views.py", "request_symbol"),
        ("views.py", "add_to_watchlist"),
        ("views.py", "remove_from_watchlist"),
        ("views.py", "report_bug"),
        ("notification_routes.py", "delete_bug_report"),
        ("notification_routes.py", "new_stock_notification"),
        ("notification_routes.py", "delete_stock_notification"),
        ("notification_routes.py", "register_push_subscription"),
        ("notification_routes.py", "revoke_push_subscription"),
        ("notification_routes.py", "follow_all_buy_signals"),
        ("notification_routes.py", "unfollow_all_buy_signals"),
        ("admin.py", "mark_bug_report_fixed"),
        ("admin.py", "add_symbol"),
        ("admin.py", "remove_symbol"),
        ("admin.py", "add_admin"),
        ("admin.py", "remove_admin"),
        ("auth.py", "logout"),
        ("auth.py", "delete_account"),
    ],
)
def test_sensitive_authenticated_mutations_declare_an_ip_limit(
    module_name: str,
    function_name: str,
) -> None:
    """Every listed user-keyed mutation also declares an independent IP key."""
    module_path = (
        Path(__file__).resolve().parents[1]
        / "stockvision_landing"
        / "web"
        / "website"
        / module_name
    )
    tree = ast.parse(module_path.read_text(encoding="utf-8"))
    function = next(
        node
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == function_name
    )
    has_ip_limit = any(
        isinstance(decorator, ast.Call)
        and isinstance(decorator.func, ast.Attribute)
        and decorator.func.attr == "limit"
        and any(
            keyword.arg == "key_func"
            and isinstance(keyword.value, ast.Name)
            and keyword.value.id == "ip_rate_limit_key"
            for keyword in decorator.keywords
        )
        for decorator in function.decorator_list
    )
    has_default_user_limit = any(
        isinstance(decorator, ast.Call)
        and isinstance(decorator.func, ast.Attribute)
        and decorator.func.attr == "limit"
        and not any(
            keyword.arg == "key_func" for keyword in decorator.keywords
        )
        for decorator in function.decorator_list
    )

    assert has_ip_limit, f"{module_name}:{function_name} lacks an IP limit"
    assert has_default_user_limit, (
        f"{module_name}:{function_name} lost its per-user limit"
    )


def test_public_prediction_api_rate_limit_returns_too_many_requests(
    rate_limited_app: Flask,
) -> None:
    """The sixty-first prediction request from one IP returns HTTP 429."""
    client = rate_limited_app.test_client()

    statuses = [
        client.get("/api/predictions").status_code
        for _ in range(61)
    ]

    assert statuses[:60] == [200] * 60
    assert statuses[60] == 429


def test_public_stock_search_rate_limit_returns_too_many_requests(
    rate_limited_app: Flask,
) -> None:
    """The thirty-first stock-list search within a minute returns HTTP 429.

    Args:
        rate_limited_app: Isolated Flask app with rate limiting enabled.

    Returns:
        None. The assertions verify the configured public search allowance.
    """
    client = rate_limited_app.test_client()

    statuses = [
        client.get("/stocks?q=aapl").status_code
        for _ in range(31)
    ]

    assert statuses[:30] == [200] * 30
    assert statuses[30] == 429


def test_responses_include_browser_security_headers(app: Flask) -> None:
    """Normal responses include clickjacking, MIME, CSP, and privacy headers."""
    response = app.test_client().get("/")

    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["Referrer-Policy"] == "strict-origin-when-cross-origin"
    assert "frame-ancestors 'none'" in response.headers["Content-Security-Policy"]
    assert "camera=()" in response.headers["Permissions-Policy"]
    assert "Strict-Transport-Security" not in response.headers


def test_https_mode_adds_hsts_and_secure_session_cookie() -> None:
    """Production HTTPS mode adds HSTS and all secure session-cookie attributes."""
    application = security_test_app(
        WTF_CSRF_ENABLED=False,
        RATELIMIT_ENABLED=False,
        HTTPS_SECURITY_ENABLED=True,
    )
    create_user(application, "Alice")

    response = application.test_client().post(
        "/login",
        data={"email": email_for("Alice"), "password": DEFAULT_PASSWORD},
    )
    cookie_header = response.headers["Set-Cookie"]

    assert response.status_code == 302
    assert response.headers["Strict-Transport-Security"] == (
        "max-age=31536000; includeSubDomains"
    )
    assert "Secure" in cookie_header
    assert "HttpOnly" in cookie_header
    assert "SameSite=Lax" in cookie_header
