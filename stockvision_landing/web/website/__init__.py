import os
from pathlib import Path

from flask import Flask
from flask_login import LoginManager
from flask_sqlalchemy import SQLAlchemy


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
    app.config["SECRET_KEY"] = os.environ.get(
        "SECRET_KEY",
        "stockvision-local-dev-secret",
    )
    app.config["SQLALCHEMY_DATABASE_URI"] = f"sqlite:///{db_path.as_posix()}"
    app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
    app.config["LIVE_PREDICTIONS_ENABLED"] = os.environ.get(
        "LIVE_PREDICTIONS_ENABLED",
        "1",
    ).strip().lower() not in {"0", "false", "no", "off"}
    if test_config:
        app.config.update(test_config)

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
