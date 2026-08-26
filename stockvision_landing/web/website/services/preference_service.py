"""Validation and persistence for authenticated presentation preferences."""

from __future__ import annotations

from sqlalchemy.exc import SQLAlchemyError

from .. import db
from ..models import User, UserPreference


THEMES = frozenset({"dark", "light", "system"})


class PreferenceValidationError(ValueError):
    """Raised when an account-preference form is malformed."""


class PreferencePersistenceError(RuntimeError):
    """Raised when a validated preference cannot be stored."""


def preference_for_user(user_id: int) -> UserPreference:
    """Return persisted preferences or an unpersisted safe default object.

    :param user_id: Authenticated user's database identifier.
    :return: Existing preference row or default dark/enabled preference.
    """
    existing = db.session.get(UserPreference, user_id)
    if existing is not None:
        return existing
    return UserPreference(
        user_id=user_id,
        theme="dark",
        forum_live_notifications=True,
    )


def update_preferences(
    user_id: int,
    theme_value: object,
    forum_live_notifications_value: object,
) -> UserPreference:
    """Validate and atomically store one user's supported settings.

    :param user_id: Authenticated user whose settings are changing.
    :param theme_value: ``dark``, ``light``, or ``system``.
    :param forum_live_notifications_value: Checkbox value ``on``/``None``.
    :return: Committed preference row.
    :raises PreferenceValidationError: If submitted values are unsupported.
    :raises PreferencePersistenceError: If the user disappeared or commit fails.
    """
    if not isinstance(theme_value, str) or theme_value not in THEMES:
        raise PreferenceValidationError("ערכת התצוגה שנבחרה אינה תקינה.")
    if forum_live_notifications_value not in {None, "on"}:
        raise PreferenceValidationError("הגדרת ההתראות החיות אינה תקינה.")
    if db.session.get(User, user_id) is None:
        raise PreferencePersistenceError("The preference owner no longer exists.")
    preference = db.session.get(UserPreference, user_id)
    if preference is None:
        preference = UserPreference(user_id=user_id)
        db.session.add(preference)
    preference.theme = theme_value
    preference.forum_live_notifications = forum_live_notifications_value == "on"
    try:
        db.session.commit()
    except SQLAlchemyError as exc:
        db.session.rollback()
        raise PreferencePersistenceError(
            "The account preferences could not be saved."
        ) from exc
    return preference
