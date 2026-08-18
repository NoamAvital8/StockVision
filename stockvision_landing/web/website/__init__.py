import os
import secrets
import sqlite3
from contextlib import nullcontext
from pathlib import Path

import click
from flask import Flask, Response
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_login import LoginManager, current_user
from flask_sqlalchemy import SQLAlchemy
from flask_wtf.csrf import CSRFProtect
from dotenv import load_dotenv
from sqlalchemy import event
from sqlalchemy.engine import Engine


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


def rate_limit_key() -> str:
    """Return the stable rate-limit identity for the current request.

    Args:
        None.

    Returns:
        User-ID key for an authenticated account or IP key for an anonymous one.
    """
    if current_user.is_authenticated:
        return f"user:{current_user.get_id()}"
    return f"ip:{get_remote_address()}"


limiter = Limiter(key_func=rate_limit_key)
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


def create_app(test_config: dict[str, object] | None = None) -> Flask:
    """Create and configure one StockVision Flask application.

    Args:
        test_config: Optional configuration overrides for tests or local tools.

    Returns:
        The fully configured Flask application.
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
    configured_secret = os.environ.get("SECRET_KEY", "").strip()
    app.config["SECRET_KEY"] = configured_secret or secrets.token_urlsafe(32)
    app.config["SQLALCHEMY_DATABASE_URI"] = f"sqlite:///{db_path.as_posix()}"
    app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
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
    app.config["ACCOUNT_EMAIL_QUEUE_CAPACITY"] = 256
    if test_config:
        app.config.update(test_config)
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

    from .services import database_service, email_service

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

    from .admin import admin
    from .auth import auth
    from .models import AdminUser, User
    from .services import notification_service, symbol_service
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

    @app.after_request
    def add_security_headers(response: Response) -> Response:
        """Apply browser security headers to every application response.

        Args:
            response: Flask response produced by the selected route.

        Returns:
            The same response with missing security headers populated.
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
        response.headers.setdefault(
            "Content-Security-Policy",
            "; ".join(
                [
                    "default-src 'self'",
                    "script-src 'self' 'unsafe-inline'",
                    "style-src 'self' 'unsafe-inline'",
                    "img-src 'self' data:",
                    "connect-src 'self'",
                    "font-src 'self'",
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

    @app.context_processor
    def inject_bug_report_idempotency_key() -> dict[str, str]:
        """Provide a unique bug-report submission key to rendered templates.

        Args:
            None.

        Returns:
            Template context containing one cryptographically random key.
        """
        return {"bug_report_idempotency_key": secrets.token_hex(32)}

    @app.context_processor
    def inject_unread_notification_count() -> dict[str, int]:
        """Provide the signed-in user's unread notification count to templates.

        :param: None.
        :return: Template context containing the unread notification count,
            zero for an anonymous visitor.
        """
        if not current_user.is_authenticated:
            return {"unread_notification_count": 0}
        return {
            "unread_notification_count": notification_service.count_unread_notifications(
                current_user.id
            )
        }

    with app.app_context():
        startup_lock = (
            database_service.runtime_database_lock(db_path)
            if uses_default_runtime_database
            else nullcontext()
        )
        with startup_lock:
            db.create_all()
            database_service.ensure_account_schema()
            symbol_service.ensure_symbol_catalog_indexes()
            symbol_service.ensure_symbol_request_company_name_column()
            notification_service.ensure_read_at_column()
            symbol_service.seed_admin_and_symbols()
            active_symbols = symbol_service.get_active_symbols()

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

    from .services.live_prediction_service import (
        get_live_prediction_service,
        reset_live_prediction_service,
    )

    if app.config["TESTING"]:
        reset_live_prediction_service()
    prediction_service = get_live_prediction_service(
        state_path=instance_path / "live_predictions.json",
        logger=app.logger,
        symbols=active_symbols,
    )
    app.extensions["live_prediction_service"] = prediction_service

    from .services.notification_service import NotificationEvaluator

    notification_evaluator = NotificationEvaluator(app.logger)

    def _evaluate_stock_notifications(prices: dict[str, float]) -> None:
        """Run the notification evaluator inside this app's context.

        :param prices: Mapping of stock symbol to newly observed close price
            for one live-prediction cycle.
        :return: None.
        """
        with app.app_context():
            notification_evaluator.on_prices_updated(prices)

    prediction_service.add_observer(_evaluate_stock_notifications)
    if app.config["LIVE_PREDICTIONS_ENABLED"]:
        prediction_service.start()
    if not app.config["TESTING"]:
        account_email_dispatcher.start()

    return app
