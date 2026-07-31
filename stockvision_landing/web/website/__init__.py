import os
import secrets
from pathlib import Path

from flask import Flask
from flask_login import LoginManager
from flask_sqlalchemy import SQLAlchemy
from dotenv import load_dotenv


ENV_FILE = Path(__file__).resolve().parents[2] / ".env"
load_dotenv(ENV_FILE, override=False)


db = SQLAlchemy()
login_manager = LoginManager()
login_manager.login_view = "auth.login"
login_manager.login_message = "יש להתחבר כדי לגשת לעמוד זה."
login_manager.login_message_category = "error"


def create_app(test_config=None):
    app = Flask(__name__, instance_relative_config=True)

    instance_path = Path(app.instance_path)
    instance_path.mkdir(parents=True, exist_ok=True)

    db_path = instance_path / "stockvision.db"
    configured_secret = os.environ.get("SECRET_KEY", "").strip()
    app.config["SECRET_KEY"] = configured_secret or secrets.token_urlsafe(32)
    app.config["SQLALCHEMY_DATABASE_URI"] = f"sqlite:///{db_path.as_posix()}"
    app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
    app.config["LIVE_PREDICTIONS_ENABLED"] = os.environ.get(
        "LIVE_PREDICTIONS_ENABLED",
        "1",
    ).strip().lower() not in {"0", "false", "no", "off"}
    if test_config:
        app.config.update(test_config)

    if not configured_secret and not app.config["TESTING"]:
        app.logger.warning(
            "SECRET_KEY is not configured; generated sessions will not survive "
            "an application restart. Set SECRET_KEY in stockvision_landing/.env."
        )

    db.init_app(app)
    login_manager.init_app(app)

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

    @app.context_processor
    def inject_bug_report_idempotency_key() -> dict[str, str]:
        return {"bug_report_idempotency_key": secrets.token_hex(32)}

    with app.app_context():
        db.create_all()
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
