import os
import secrets
import sqlite3
from contextlib import nullcontext
from datetime import datetime
from pathlib import Path

import click
from flask import (
    Flask,
    Response,
    current_app,
    jsonify,
    make_response,
    render_template,
    request,
)
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_login import LoginManager, current_user
from flask_sqlalchemy import SQLAlchemy
from flask_wtf.csrf import CSRFProtect
from dotenv import load_dotenv
from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlalchemy.exc import OperationalError
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.exceptions import HTTPException


ENV_FILE = Path(__file__).resolve().parents[2] / ".env"
load_dotenv(ENV_FILE, override=False)


db = SQLAlchemy()
login_manager = LoginManager()
csrf = CSRFProtect()


@event.listens_for(Engine, "connect")
def enable_sqlite_foreign_keys(
    dbapi_connection: object,
    connection_record: object,
) -> None:
    """Enable declared foreign-key constraints on every SQLite connection.

    Args:
        dbapi_connection: Newly opened database-driver connection.
        connection_record: SQLAlchemy connection-pool metadata, unused here.

    Returns:
        None. SQLite foreign-key enforcement is enabled for the connection.
    """
    del connection_record
    if not isinstance(dbapi_connection, sqlite3.Connection):
        return
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA foreign_keys=ON")
    finally:
        cursor.close()


def ip_rate_limit_key() -> str:
    """Return an IP-only key for an independent request limit.

    ``request.remote_addr`` is used through Flask-Limiter's helper so an
    explicitly configured :class:`~werkzeug.middleware.proxy_fix.ProxyFix`
    policy is applied consistently. Forwarded headers remain untrusted when
    ``TRUSTED_PROXY_HOPS`` is zero, which is the default.

    Returns:
        A namespaced client-address key suitable for Flask-Limiter.
    """
    return f"ip:{get_remote_address()}"


def rate_limit_key() -> str:
    """Return the stable rate-limit identity for the current request.

    Args:
        None.

    Returns:
        User-ID key for an authenticated account or IP key for an anonymous one.
    """
    if current_user.is_authenticated:
        return f"user:{current_user.get_id()}"
    return ip_rate_limit_key()


def _global_user_minute_limit() -> str:
    return str(current_app.config["GLOBAL_USER_RATE_LIMIT"])


def _global_user_hour_limit() -> str:
    return str(current_app.config["GLOBAL_USER_HOURLY_RATE_LIMIT"])


def _global_ip_minute_limit() -> str:
    return str(current_app.config["GLOBAL_IP_RATE_LIMIT"])


def _global_ip_hour_limit() -> str:
    return str(current_app.config["GLOBAL_IP_HOURLY_RATE_LIMIT"])


def _global_rate_limit_exempt() -> bool:
    """Exclude immutable assets and infrastructure probes from user budgets."""
    return request.endpoint in {
        "static",
        "notifications.notification_service_worker",
        "notifications.web_app_manifest",
        "views.liveness_status",
        "views.status",
    }


limiter = Limiter(key_func=rate_limit_key)


@limiter.limit(
    _global_user_minute_limit,
    key_func=rate_limit_key,
    scope="global-user-minute",
    exempt_when=_global_rate_limit_exempt,
)
@limiter.limit(
    _global_user_hour_limit,
    key_func=rate_limit_key,
    scope="global-user-hour",
    exempt_when=_global_rate_limit_exempt,
)
@limiter.limit(
    _global_ip_minute_limit,
    key_func=ip_rate_limit_key,
    scope="global-ip-minute",
    exempt_when=_global_rate_limit_exempt,
)
@limiter.limit(
    _global_ip_hour_limit,
    key_func=ip_rate_limit_key,
    scope="global-ip-hour",
    exempt_when=_global_rate_limit_exempt,
)
def enforce_global_request_limits() -> None:
    """Charge every non-static request to both account and IP budgets."""
login_manager.login_view = "auth.login"
login_manager.login_message = "יש להתחבר כדי לגשת לעמוד זה."
login_manager.login_message_category = "error"


def environment_flag(name: str, default: bool = False) -> bool:
    """Parse one environment setting as a boolean flag.

    Args:
        name: Case-sensitive environment-variable name.
        default: Boolean used when the variable is absent.

    Returns:
        True for ``1``, ``true``, ``yes``, or ``on``; otherwise False.
    """
    fallback = "1" if default else "0"
    return os.environ.get(name, fallback).strip().lower() in {"1", "true", "yes", "on"}


def _validated_trusted_proxy_hops(value: object) -> int:
    """Validate the exact number of trusted ``X-Forwarded-For`` hops.

    The setting is deliberately an exact, bounded integer rather than a
    general "trust proxy" switch. Enabling it is safe only when direct access
    to the application is blocked and every request crosses that many trusted
    proxies, each of which replaces untrusted forwarded headers.

    Args:
        value: Configuration value supplied by the environment or a test.

    Returns:
        An integer from zero (forwarded headers ignored) through ten.

    Raises:
        ValueError: If the value is not an integer in the supported range.
    """
    if isinstance(value, bool):
        raise ValueError("TRUSTED_PROXY_HOPS must be an integer from 0 to 10.")
    if isinstance(value, int):
        hops = value
    elif isinstance(value, str):
        normalized = value.strip()
        if not normalized.isascii() or not normalized.isdecimal():
            raise ValueError(
                "TRUSTED_PROXY_HOPS must be an integer from 0 to 10."
            )
        hops = int(normalized)
    else:
        raise ValueError("TRUSTED_PROXY_HOPS must be an integer from 0 to 10.")
    if hops < 0 or hops > 10:
        raise ValueError("TRUSTED_PROXY_HOPS must be an integer from 0 to 10.")
    return hops


def _validated_database_connect_timeout(value: object) -> int:
    """Return a bounded Postgres connection timeout in seconds."""
    if isinstance(value, bool):
        raise ValueError("DB_CONNECT_TIMEOUT_SECONDS must be an integer from 1 to 30.")
    if isinstance(value, int):
        timeout = value
    elif isinstance(value, str):
        normalized = value.strip()
        if not normalized.isascii() or not normalized.isdecimal():
            raise ValueError(
                "DB_CONNECT_TIMEOUT_SECONDS must be an integer from 1 to 30."
            )
        timeout = int(normalized)
    else:
        raise ValueError("DB_CONNECT_TIMEOUT_SECONDS must be an integer from 1 to 30.")
    if timeout < 1 or timeout > 30:
        raise ValueError("DB_CONNECT_TIMEOUT_SECONDS must be an integer from 1 to 30.")
    return timeout


def _configure_yfinance_cache(app: Flask) -> None:
    """Point yfinance at an application-owned writable cache directory."""
    cache_dir = str(app.config.get("YFINANCE_CACHE_DIR", "")).strip()
    if not cache_dir:
        return
    cache_path = Path(cache_dir).expanduser().resolve()
    cache_path.mkdir(parents=True, exist_ok=True)
    try:
        import yfinance as yf
    except ImportError:
        return
    yf.set_tz_cache_location(str(cache_path))


def create_app(test_config: dict[str, object] | None = None) -> Flask:
    """Create and configure one StockVision Flask application.

    :param test_config: Optional configuration overrides for tests or local
        tools.
    :return: The fully configured Flask application.
    """
    configured_instance_path = None
    if test_config and test_config.get("INSTANCE_PATH") is not None:
        configured_instance_path = str(
            Path(test_config["INSTANCE_PATH"]).expanduser().resolve()
        )
    app = Flask(
        __name__,
        instance_relative_config=True,
        instance_path=configured_instance_path,
    )

    instance_path = Path(app.instance_path)
    instance_path.mkdir(parents=True, exist_ok=True)

    db_path = instance_path / "stockvision.db"
    configured_database_url = os.environ.get("DATABASE_URL", "").strip()
    service_role = os.environ.get(
        "STOCKVISION_SERVICE_ROLE",
        "combined",
    ).strip().lower()
    if service_role not in {"combined", "web", "prediction"}:
        raise ValueError(
            "STOCKVISION_SERVICE_ROLE must be combined, web, or prediction."
        )
    configured_secret = os.environ.get("SECRET_KEY", "").strip()
    app.config["SECRET_KEY"] = configured_secret or secrets.token_urlsafe(32)
    app.config["SQLALCHEMY_DATABASE_URI"] = (
        configured_database_url or f"sqlite:///{db_path.as_posix()}"
    )
    app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
    app.config["STOCKVISION_SERVICE_ROLE"] = service_role
    app.config["MAX_CONTENT_LENGTH"] = int(
        os.environ.get("MAX_REQUEST_BYTES", str(3 * 1024 * 1024))
    )
    app.config["FORUM_IMAGE_MAX_BYTES"] = int(
        os.environ.get("FORUM_IMAGE_MAX_BYTES", str(2 * 1024 * 1024))
    )
    app.config["FORUM_VIDEO_MAX_BYTES"] = int(
        os.environ.get("FORUM_VIDEO_MAX_BYTES", str(1024 * 1024))
    )
    app.config["CHAT_IMAGE_MAX_BYTES"] = int(
        os.environ.get("CHAT_IMAGE_MAX_BYTES", str(1024 * 1024))
    )
    app.config["CHAT_VIDEO_MAX_BYTES"] = int(
        os.environ.get("CHAT_VIDEO_MAX_BYTES", str(1024 * 1024))
    )
    app.config["FORUM_VIDEO_PROBE_TIMEOUT_SECONDS"] = os.environ.get(
        "FORUM_VIDEO_PROBE_TIMEOUT_SECONDS",
        "5",
    ).strip()
    app.config["CLAMAV_HOST"] = os.environ.get("CLAMAV_HOST", "").strip()
    app.config["CLAMAV_PORT"] = os.environ.get("CLAMAV_PORT", "3310").strip()
    app.config["CLAMAV_TIMEOUT_SECONDS"] = os.environ.get(
        "CLAMAV_TIMEOUT_SECONDS",
        "3",
    ).strip()
    app.config["FORUM_VIDEO_VIRUS_SCAN_REQUIRED"] = environment_flag(
        "FORUM_VIDEO_VIRUS_SCAN_REQUIRED",
        False,
    )
    app.config["FORUM_MEDIA_VIRUS_SCAN_REQUIRED"] = environment_flag(
        "FORUM_MEDIA_VIRUS_SCAN_REQUIRED",
        app.config["FORUM_VIDEO_VIRUS_SCAN_REQUIRED"],
    )
    app.config["FORUM_COLD_SEED_ENABLED"] = environment_flag(
        "FORUM_COLD_SEED_ENABLED",
        True,
    )
    app.config["CHAT_DEMO_SEED_ENABLED"] = environment_flag(
        "CHAT_DEMO_SEED_ENABLED",
        False,
    )
    app.config["CHAT_DEMO_PASSWORD"] = os.environ.get(
        "CHAT_DEMO_PASSWORD",
        "",
    )
    app.config["FORUM_UPLOAD_DIR"] = str(instance_path / "forum_uploads")
    Path(app.config["FORUM_UPLOAD_DIR"]).mkdir(parents=True, exist_ok=True)
    app.config["CHAT_UPLOAD_DIR"] = str(
        Path(app.config["FORUM_UPLOAD_DIR"]) / "chat"
    )
    Path(app.config["CHAT_UPLOAD_DIR"]).mkdir(parents=True, exist_ok=True)
    app.config["WTF_CSRF_ENABLED"] = True
    app.config["RATELIMIT_ENABLED"] = True
    app.config["RATELIMIT_STORAGE_URI"] = os.environ.get(
        "RATELIMIT_STORAGE_URI",
        "memory://",
    )
    app.config["RATELIMIT_KEY_PREFIX"] = os.environ.get(
        "RATELIMIT_KEY_PREFIX",
        "stockvision",
    )
    app.config["RATELIMIT_HEADERS_ENABLED"] = True
    app.config["GLOBAL_USER_RATE_LIMIT"] = os.environ.get(
        "GLOBAL_USER_RATE_LIMIT",
        "200 per minute",
    ).strip()
    app.config["GLOBAL_USER_HOURLY_RATE_LIMIT"] = os.environ.get(
        "GLOBAL_USER_HOURLY_RATE_LIMIT",
        "5000 per hour",
    ).strip()
    app.config["GLOBAL_IP_RATE_LIMIT"] = os.environ.get(
        "GLOBAL_IP_RATE_LIMIT",
        "800 per minute",
    ).strip()
    app.config["GLOBAL_IP_HOURLY_RATE_LIMIT"] = os.environ.get(
        "GLOBAL_IP_HOURLY_RATE_LIMIT",
        "20000 per hour",
    ).strip()
    app.config["TRUSTED_PROXY_HOPS"] = os.environ.get(
        "TRUSTED_PROXY_HOPS",
        "0",
    ).strip()
    app.config["TURNSTILE_ENABLED"] = environment_flag(
        "TURNSTILE_ENABLED",
        True,
    )
    app.config["TURNSTILE_TEST_MODE"] = environment_flag(
        "TURNSTILE_TEST_MODE",
        False,
    )
    app.config["TURNSTILE_SITE_KEY"] = os.environ.get(
        "TURNSTILE_SITE_KEY",
        "",
    ).strip()
    app.config["TURNSTILE_SECRET_KEY"] = os.environ.get(
        "TURNSTILE_SECRET_KEY",
        "",
    )
    app.config["TURNSTILE_EXPECTED_ACTION"] = os.environ.get(
        "TURNSTILE_EXPECTED_ACTION",
        "register",
    ).strip()
    app.config["TURNSTILE_EXPECTED_HOSTNAME"] = os.environ.get(
        "TURNSTILE_EXPECTED_HOSTNAME",
        "",
    ).strip()
    app.config["TURNSTILE_TIMEOUT_SECONDS"] = os.environ.get(
        "TURNSTILE_TIMEOUT_SECONDS",
        "5",
    ).strip()
    app.config["HOME_MARKET_DATA_ENABLED"] = environment_flag(
        "HOME_MARKET_DATA_ENABLED",
        True,
    )
    app.config["HOME_MARKET_CACHE_TTL_SECONDS"] = os.environ.get(
        "HOME_MARKET_CACHE_TTL_SECONDS",
        "300",
    ).strip()
    app.config["MARKET_NEWS_ENABLED"] = environment_flag(
        "MARKET_NEWS_ENABLED",
        True,
    )
    app.config["MARKET_NEWS_CACHE_TTL_SECONDS"] = os.environ.get(
        "MARKET_NEWS_CACHE_TTL_SECONDS",
        "600",
    ).strip()
    app.config["DISPLAY_TIMEZONE"] = "Asia/Jerusalem"
    app.config["HTTPS_SECURITY_ENABLED"] = environment_flag(
        "HTTPS_SECURITY_ENABLED",
    )
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["SESSION_COOKIE_SECURE"] = app.config["HTTPS_SECURITY_ENABLED"]
    app.config["LIVE_PREDICTIONS_ENABLED"] = os.environ.get(
        "LIVE_PREDICTIONS_ENABLED",
        "1",
    ).strip().lower() not in {"0", "false", "no", "off"}
    app.config["LIVE_PREDICTION_STATE_PATH"] = os.environ.get(
        "LIVE_PREDICTION_STATE_PATH",
        str(instance_path / "live_predictions.json"),
    )
    app.config["EMAIL_VERIFICATION_REQUIRED"] = environment_flag(
        "EMAIL_VERIFICATION_REQUIRED",
        True,
    )
    app.config["APP_BASE_URL"] = os.environ.get(
        "APP_BASE_URL",
        "http://127.0.0.1:5000",
    ).strip()
    app.config["SMTP_HOST"] = os.environ.get(
        "SMTP_HOST",
        "smtp.gmail.com",
    ).strip()
    app.config["SMTP_PORT"] = os.environ.get("SMTP_PORT", "587").strip()
    app.config["SMTP_USERNAME"] = os.environ.get("SMTP_USERNAME", "").strip()
    app.config["SMTP_PASSWORD"] = os.environ.get("SMTP_PASSWORD", "")
    app.config["SMTP_FROM_EMAIL"] = os.environ.get(
        "SMTP_FROM_EMAIL",
        "",
    ).strip()
    app.config["SMTP_STARTTLS"] = environment_flag("SMTP_STARTTLS", True)
    app.config["SMTP_TIMEOUT_SECONDS"] = os.environ.get(
        "SMTP_TIMEOUT_SECONDS",
        "20",
    ).strip()
    app.config["BUG_REPORT_EMAIL_TO"] = (
        os.environ.get("BUG_REPORT_EMAIL_TO", "").strip()
        or app.config["SMTP_USERNAME"]
    )
    app.config["YFINANCE_CACHE_DIR"] = os.environ.get(
        "YFINANCE_CACHE_DIR",
        "",
    ).strip()
    app.config["VAPID_PUBLIC_KEY"] = os.environ.get(
        "VAPID_PUBLIC_KEY",
        "",
    ).strip()
    app.config["VAPID_PRIVATE_KEY"] = os.environ.get(
        "VAPID_PRIVATE_KEY",
        "",
    ).strip()
    app.config["VAPID_CLAIMS_SUBJECT"] = os.environ.get(
        "VAPID_CLAIMS_SUBJECT",
        "",
    ).strip()
    app.config["ACCOUNT_EMAIL_QUEUE_CAPACITY"] = 256
    if test_config:
        app.config.update(test_config)
        if (
            "BUG_REPORT_EMAIL_TO" not in test_config
            and not app.config["BUG_REPORT_EMAIL_TO"]
        ):
            app.config["BUG_REPORT_EMAIL_TO"] = app.config["SMTP_USERNAME"]
        if "SESSION_COOKIE_SECURE" not in test_config:
            app.config["SESSION_COOKIE_SECURE"] = app.config[
                "HTTPS_SECURITY_ENABLED"
            ]
    if app.config["TESTING"]:
        if not test_config or "WTF_CSRF_ENABLED" not in test_config:
            app.config["WTF_CSRF_ENABLED"] = False
        if not test_config or "RATELIMIT_ENABLED" not in test_config:
            app.config["RATELIMIT_ENABLED"] = False
        if not test_config or "EMAIL_VERIFICATION_REQUIRED" not in test_config:
            app.config["EMAIL_VERIFICATION_REQUIRED"] = False
        if not test_config or "TURNSTILE_ENABLED" not in test_config:
            app.config["TURNSTILE_ENABLED"] = False
        if not test_config or "HOME_MARKET_DATA_ENABLED" not in test_config:
            app.config["HOME_MARKET_DATA_ENABLED"] = False
        if not test_config or "MARKET_NEWS_ENABLED" not in test_config:
            app.config["MARKET_NEWS_ENABLED"] = False
        if not test_config or "LIVE_PREDICTION_STATE_PATH" not in test_config:
            app.config["LIVE_PREDICTION_STATE_PATH"] = str(
                instance_path
                / f"test-live-predictions-{secrets.token_hex(12)}.json"
            )
        if not test_config or "FORUM_COLD_SEED_ENABLED" not in test_config:
            app.config["FORUM_COLD_SEED_ENABLED"] = False
        if not test_config or "CHAT_DEMO_SEED_ENABLED" not in test_config:
            app.config["CHAT_DEMO_SEED_ENABLED"] = False

    engine_options = dict(app.config.get("SQLALCHEMY_ENGINE_OPTIONS") or {})
    engine_options.setdefault("pool_pre_ping", True)
    if str(app.config["SQLALCHEMY_DATABASE_URI"]).startswith("postgresql"):
        connect_args = dict(engine_options.get("connect_args") or {})
        connect_args.setdefault(
            "connect_timeout",
            _validated_database_connect_timeout(
                os.environ.get("DB_CONNECT_TIMEOUT_SECONDS", "2")
            ),
        )
        engine_options["connect_args"] = connect_args
    app.config["SQLALCHEMY_ENGINE_OPTIONS"] = engine_options
    _configure_yfinance_cache(app)

    trusted_proxy_hops = _validated_trusted_proxy_hops(
        app.config["TRUSTED_PROXY_HOPS"]
    )
    app.config["TRUSTED_PROXY_HOPS"] = trusted_proxy_hops
    if trusted_proxy_hops:
        app.wsgi_app = ProxyFix(
            app.wsgi_app,
            x_for=trusted_proxy_hops,
            x_proto=0,
            x_host=0,
            x_port=0,
            x_prefix=0,
        )

    from .services import (
        chat_demo_seed_service,
        chat_media_service,
        database_service,
        email_service,
        forum_seed_service,
        forum_video_service,
        human_verification_service,
        time_service,
    )

    uses_default_runtime_database = (
        app.config["SQLALCHEMY_DATABASE_URI"]
        == f"sqlite:///{db_path.as_posix()}"
    )
    if uses_default_runtime_database:
        with database_service.runtime_database_lock(db_path):
            database_service.initialize_runtime_database(
                db_path,
                Path(__file__).resolve().parents[1]
                / "seed"
                / "stockvision_seed.db",
            )

    if not configured_secret and not app.config["TESTING"]:
        app.logger.warning(
            "SECRET_KEY is not configured; generated sessions will not survive "
            "an application restart. Set SECRET_KEY in stockvision_landing/.env."
        )

    db.init_app(app)
    login_manager.init_app(app)
    csrf.init_app(app)
    limiter.init_app(app)
    if app.config["RATELIMIT_ENABLED"]:
        app.before_request(enforce_global_request_limits)

    from .admin import admin
    from .api import api
    from .auth import auth
    from .chat import chat
    from .forum import forum
    from . import chat_models  # noqa: F401 - register private-chat tables
    from . import forum_models  # noqa: F401 - register forum tables in metadata
    from .chat_models import ChatMessage
    from .forum_models import ForumComment, ForumPost
    from .models import AdminUser, User
    from .notification_routes import notifications
    from .services import symbol_service
    from .views import views

    @login_manager.user_loader
    def load_user(user_id: str) -> User | None:
        """Load one Flask-Login user from its serialized integer ID.

        Args:
            user_id: User identifier stored in the signed session cookie.

        Returns:
            Matching user record, or None when the account no longer exists.
        """
        try:
            normalized_id = int(user_id)
        except (TypeError, ValueError):
            return None
        return db.session.get(User, normalized_id)

    app.register_blueprint(views)
    app.register_blueprint(auth)
    app.register_blueprint(admin)
    app.register_blueprint(notifications)
    app.register_blueprint(forum)
    app.register_blueprint(chat)
    app.register_blueprint(api)
    app.add_template_filter(
        time_service.format_israel_datetime,
        "israel_datetime",
    )
    app.add_template_filter(
        time_service.israel_datetime_iso,
        "israel_datetime_iso",
    )

    @app.cli.command("refresh-symbol-catalog")
    def refresh_symbol_catalog_command() -> None:
        """Download the official US symbol/name catalog into the local database.

        Args:
            None.

        Returns:
            None. Import statistics are printed after the database is updated.
        """
        result = symbol_service.refresh_nasdaq_symbol_catalog()
        click.echo(
            "Stored {stored_records} official symbol/name pairs; excluded "
            "{excluded_records} rows across {ambiguous_names} ambiguous "
            "company names.".format(**result)
        )

    @app.cli.command("grant-admin")
    @click.argument("email")
    def grant_admin_command(email: str) -> None:
        """Grant administrator access to an existing verified account.

        Args:
            email: Registered email supplied as the CLI command argument.

        Returns:
            None. A confirmation is printed after the grant is persisted.

        Raises:
            click.ClickException: If the account is missing, unverified, or
                already has administrator access.
        """
        normalized_email = email.strip().lower()
        user = User.query.filter_by(email=normalized_email).first()
        if user is None:
            raise click.ClickException("No registered user has this email.")
        if user.email_verified_at is None:
            raise click.ClickException("The user's email is not verified.")
        if AdminUser.query.filter_by(user_id=user.id).first() is not None:
            raise click.ClickException("This user is already an administrator.")

        db.session.add(
            AdminUser(
                user_id=user.id,
                email=user.email,
                added_by_user_id=None,
            )
        )
        db.session.commit()
        click.echo(f"Administrator access granted to {user.email}.")

    @app.cli.command("check-account-email")
    def check_account_email_command() -> None:
        """Send one self-addressed message through the configured live SMTP path.

        Returns:
            None. A success line is emitted only after SMTP accepts the message.

        Raises:
            click.ClickException: If configuration or SMTP delivery fails.
        """
        from .services import email_service

        recipient = str(app.config.get("SMTP_USERNAME", "")).strip()
        try:
            email_service.send_email(
                recipient,
                "StockVision deployment email check",
                "This automated self-addressed message confirms that the "
                "deployed website can authenticate and submit account email "
                "through its configured SMTP provider.",
            )
        except (
            email_service.EmailConfigurationError,
            email_service.EmailDeliveryError,
        ) as exc:
            raise click.ClickException(
                "The account-email delivery check failed."
            ) from exc
        click.echo("Account-email delivery check accepted by SMTP.")

    @app.after_request
    def add_security_headers(response: Response) -> Response:
        """Apply browser security headers to every application response.

        :param response: Flask response produced by the selected route.
        :return: The same response with missing security headers populated,
            including the Turnstile script/frame origin only when enabled.
        """
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault(
            "Referrer-Policy",
            "strict-origin-when-cross-origin",
        )
        response.headers.setdefault(
            "Permissions-Policy",
            "camera=(), microphone=(), geolocation=()",
        )
        script_source = "script-src 'self' 'unsafe-inline'"
        frame_source = "frame-src 'self'"
        if human_verification_service.turnstile_is_enabled():
            script_source += " https://challenges.cloudflare.com"
            frame_source += " https://challenges.cloudflare.com"
        response.headers.setdefault(
            "Content-Security-Policy",
            "; ".join(
                [
                    "default-src 'self'",
                    script_source,
                    "style-src 'self' 'unsafe-inline'",
                    "img-src 'self' data:",
                    "connect-src 'self'",
                    "font-src 'self'",
                    "manifest-src 'self'",
                    "worker-src 'self'",
                    frame_source,
                    "frame-ancestors 'none'",
                    "base-uri 'self'",
                    "form-action 'self'",
                ]
            ),
        )
        if app.config["HTTPS_SECURITY_ENABLED"]:
            response.headers.setdefault(
                "Strict-Transport-Security",
                "max-age=31536000; includeSubDomains",
            )
        return response

    def _client_prefers_json_error() -> bool:
        """Decide whether the current request expects a JSON error body.
        True when the request body was JSON or the client's Accept header
        explicitly prefers application/json over text/html; False for an
        ordinary browser page load, which keeps Flask's normal HTML error
        page unchanged.
        :return: Whether the response should use the JSON error envelope.
        """
        if request.is_json:
            return True
        accept = request.accept_mimetypes
        json_quality = accept.quality("application/json")
        html_quality = accept.quality("text/html")
        return json_quality > 0 and json_quality >= html_quality

    @app.errorhandler(HTTPException)
    def handle_http_exception(error: HTTPException) -> Response | tuple[str, int]:
        """Return consistent JSON API errors or a Hebrew browser error page.

        API clients retain stable machine-readable error names and messages.
        Ordinary website navigation receives a safe Hebrew explanation instead
        of Werkzeug's English default page, keeping the visible site's language
        consistent without exposing internal exception details.

        :param error: The HTTP exception Flask/Werkzeug is about to render.
        :return: A JSON error body for JSON-preferring clients or a rendered
            Hebrew HTML response with the original status code.
        """
        if not _client_prefers_json_error():
            error_copy = {
                400: ("בקשה לא תקינה", "לא ניתן לעבד את הבקשה. בדקו את הפרטים ונסו שוב."),
                401: ("נדרשת התחברות", "יש להתחבר כדי לבצע פעולה זו."),
                403: ("אין הרשאה", "אין לכם הרשאה לבצע פעולה זו."),
                404: ("העמוד לא נמצא", "העמוד או הפריט שביקשתם אינם קיימים."),
                405: ("פעולה לא נתמכת", "לא ניתן לבצע פעולה זו בדרך שנבחרה."),
                409: ("התנגשות בבקשה", "לא ניתן להשלים את הפעולה במצב הנוכחי."),
                413: ("התוכן גדול מדי", "התוכן שנשלח חורג מהמגבלה המותרת."),
                415: ("סוג תוכן לא נתמך", "סוג התוכן שנשלח אינו נתמך."),
                422: ("לא ניתן לעבד את הנתונים", "הנתונים תקינים במבנה אך לא ניתנים לעיבוד."),
                429: ("יותר מדי בקשות", "נשלחו בקשות רבות מדי. המתינו מעט ונסו שוב."),
                500: ("שגיאת שרת", "אירעה שגיאה בלתי צפויה. נסו שוב מאוחר יותר."),
                502: ("שירות חיצוני נכשל", "שירות חיצוני אינו זמין כרגע. נסו שוב מאוחר יותר."),
                503: ("השירות אינו זמין", "השירות אינו זמין כרגע. נסו שוב מאוחר יותר."),
            }
            status_code = error.code or 500
            error_title, error_message = error_copy.get(
                status_code,
                ("לא ניתן להשלים את הבקשה", "אירעה שגיאה. נסו שוב מאוחר יותר."),
            )
            return (
                render_template(
                    "error.html",
                    status_code=status_code,
                    error_title=error_title,
                    error_message=error_message,
                ),
                status_code,
            )
        code_slug = (error.name or "error").strip().lower().replace(" ", "_").replace("-", "_")
        response = jsonify(
            {
                "error": code_slug,
                "message": error.description or error.name,
            }
        )
        response.status_code = error.code or 500
        return response

    @app.errorhandler(OperationalError)
    def handle_database_connectivity_error(error: OperationalError) -> Response:
        """Return a controlled outage response for transient DB connectivity loss."""
        db.session.rollback()
        app.logger.warning(
            "Database connectivity failed during %s %s: %s",
            request.method,
            request.path,
            error.__class__.__name__,
        )
        if _client_prefers_json_error():
            response = jsonify(
                {
                    "error": "service_unavailable",
                    "message": "A required database dependency is unavailable.",
                }
            )
            response.status_code = 503
            response.headers["Retry-After"] = "5"
            return response
        response = make_response(
            render_template(
                "error.html",
                status_code=503,
                error_title="השירות אינו זמין",
                error_message="השירות אינו זמין כרגע. נסו שוב מאוחר יותר.",
            ),
            503,
        )
        response.headers["Retry-After"] = "5"
        return response

    @app.context_processor
    def inject_bug_report_idempotency_key() -> dict[str, str]:
        """Provide a unique bug-report submission key to rendered templates.

        Args:
            None.

        Returns:
            Template context containing one cryptographically random key.
        """
        return {"bug_report_idempotency_key": secrets.token_hex(32)}

    with app.app_context():
        startup_lock = (
            database_service.runtime_database_lock(db_path)
            if uses_default_runtime_database
            else nullcontext()
        )
        with startup_lock:
            db.create_all()
            database_service.ensure_notification_schema()
            database_service.seed_public_data_from_sqlite(
                Path(__file__).resolve().parents[1]
                / "seed"
                / "stockvision_seed.db",
            )
            database_service.ensure_account_schema()
            database_service.ensure_bug_report_schema()
            database_service.ensure_forum_schema()
            database_service.ensure_chat_schema()
            if app.config["CHAT_DEMO_SEED_ENABLED"]:
                chat_demo_seed_service.seed_chat_demo_users(
                    app.config["CHAT_DEMO_PASSWORD"]
                )
            if app.config["FORUM_COLD_SEED_ENABLED"]:
                forum_seed_service.seed_forum_if_empty()
            symbol_service.ensure_symbol_catalog_indexes()
            symbol_service.ensure_symbol_request_company_name_column()
            symbol_service.seed_admin_and_symbols()
            active_symbols = symbol_service.get_active_symbols()

            if not app.config["TESTING"]:
                referenced_videos = {
                    filename
                    for (filename,) in db.session.query(ForumPost.video_filename)
                    .filter(ForumPost.video_filename.is_not(None))
                    if isinstance(filename, str)
                }
                referenced_videos.update(
                    filename
                    for (filename,) in db.session.query(ForumComment.video_filename)
                    .filter(ForumComment.video_filename.is_not(None))
                    if isinstance(filename, str)
                )
                cleanup = forum_video_service.reconcile_video_storage(
                    referenced_videos
                )
                if cleanup["pending"] or cleanup["orphans"]:
                    app.logger.info(
                        "Reconciled forum video storage: %s pending, %s orphaned.",
                        cleanup["pending"],
                        cleanup["orphans"],
                    )
                referenced_chat_media = {
                    filename
                    for image_filename, video_filename in db.session.query(
                        ChatMessage.image_filename,
                        ChatMessage.video_filename,
                    )
                    for filename in (image_filename, video_filename)
                    if isinstance(filename, str)
                }
                chat_cleanup = chat_media_service.reconcile_chat_storage(
                    referenced_chat_media
                )
                if any(chat_cleanup.values()):
                    app.logger.info(
                        "Reconciled private chat storage: %s images, %s "
                        "pending, %s videos.",
                        chat_cleanup["images"],
                        chat_cleanup["pending"],
                        chat_cleanup["videos"],
                    )

        if (
            app.config["EMAIL_VERIFICATION_REQUIRED"]
            and not app.config["TESTING"]
            and not email_service.smtp_configuration_is_ready()
        ):
            app.logger.warning(
                "EMAIL_VERIFICATION_REQUIRED is enabled but SMTP settings are "
                "incomplete; verification and password-reset emails will not "
                "be delivered. Set SMTP_* in stockvision_landing/.env."
            )

    from .services.account_email_dispatcher import AccountEmailDispatcher

    account_email_dispatcher = AccountEmailDispatcher(
        app,
        capacity=app.config["ACCOUNT_EMAIL_QUEUE_CAPACITY"],
    )
    app.extensions["account_email_dispatcher"] = account_email_dispatcher

    from .services import notification_service
    from .services.notification_dispatcher import NotificationDispatcher
    notification_dispatcher = NotificationDispatcher(app)
    app.extensions["notification_dispatcher"] = notification_dispatcher

    from .services.self_chat_cleanup_service import SelfChatCleanupService
    self_chat_cleanup = SelfChatCleanupService(app)
    app.extensions["self_chat_cleanup_service"] = self_chat_cleanup

    from .services.live_prediction_service import (
        get_live_prediction_service,
        reset_live_prediction_service,
    )

    if app.config["TESTING"]:
        reset_live_prediction_service()
    prediction_state_path = Path(
        str(app.config["LIVE_PREDICTION_STATE_PATH"])
    ).expanduser().resolve()

    def publish_prediction_notifications(
        prediction_updates: dict[str, dict[str, object]],
        observed_at: datetime,
    ) -> None:
        """Evaluate price rules and BUY transitions after one worker cycle."""
        with app.app_context():
            notification_service.evaluate_prediction_publication(
                prediction_updates,
                observed_at,
            )

    def load_active_prediction_symbols() -> list[str]:
        """Read the latest administrator-managed prediction symbol set."""
        with app.app_context():
            return symbol_service.get_active_symbols()

    prediction_service = get_live_prediction_service(
        state_path=prediction_state_path,
        logger=app.logger,
        symbols=active_symbols,
        publication_callback=(
            publish_prediction_notifications
            if service_role in {"combined", "prediction"}
            else None
        ),
        symbol_source=(
            load_active_prediction_symbols
            if service_role in {"combined", "prediction"}
            else None
        ),
    )
    app.extensions["live_prediction_service"] = prediction_service
    if (
        app.config["LIVE_PREDICTIONS_ENABLED"]
        and service_role in {"combined", "prediction"}
    ):
        prediction_service.start()
    if (
        not app.config["TESTING"]
        and service_role in {"combined", "web"}
    ):
        account_email_dispatcher.start()
        notification_dispatcher.start()
        self_chat_cleanup.start()

    return app
