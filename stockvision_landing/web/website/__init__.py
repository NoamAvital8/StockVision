import os
import secrets
from pathlib import Path

import click
from flask import Flask
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_login import LoginManager, current_user
from flask_sqlalchemy import SQLAlchemy
from flask_wtf.csrf import CSRFProtect
from dotenv import load_dotenv


ENV_FILE = Path(__file__).resolve().parents[2] / ".env"
load_dotenv(ENV_FILE, override=False)


db = SQLAlchemy()
login_manager = LoginManager()
csrf = CSRFProtect()


def rate_limit_key() -> str:
    """Rate-limit signed-in users by account and anonymous users by IP address."""
    if current_user.is_authenticated:
        return f"user:{current_user.get_id()}"
    return f"ip:{get_remote_address()}"


limiter = Limiter(key_func=rate_limit_key)
login_manager.login_view = "auth.login"
login_manager.login_message = "יש להתחבר כדי לגשת לעמוד זה."
login_manager.login_message_category = "error"


def environment_flag(name: str, default: bool = False) -> bool:
    """Return one environment setting as a boolean flag."""
    fallback = "1" if default else "0"
    return os.environ.get(name, fallback).strip().lower() in {"1", "true", "yes", "on"}


def create_app(test_config: dict[str, object] | None = None) -> Flask:
    """Create and configure one StockVision Flask application.

    Args:
        test_config: Optional configuration overrides for tests or local tools.

    Returns:
        The fully configured Flask application.
    """
    app = Flask(__name__, instance_relative_config=True)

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
    from .models import User
    from .services import symbol_service
    from .views import views

    @login_manager.user_loader
    def load_user(user_id):
        return db.session.get(User, int(user_id))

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

    @app.after_request
    def add_security_headers(response):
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
        return {"bug_report_idempotency_key": secrets.token_hex(32)}

    with app.app_context():
        db.create_all()
        symbol_service.ensure_symbol_catalog_indexes()
        symbol_service.ensure_symbol_request_company_name_column()
        symbol_service.seed_admin_and_symbols()
        active_symbols = symbol_service.get_active_symbols()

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
    if app.config["LIVE_PREDICTIONS_ENABLED"]:
        prediction_service.start()

    return app
