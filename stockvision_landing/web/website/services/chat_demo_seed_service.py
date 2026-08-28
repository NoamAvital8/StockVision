"""Create explicitly enabled, login-capable users for local chat demos."""

from __future__ import annotations

from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from .. import db
from ..models import User, utc_now
from . import account_service


CHAT_DEMO_ACCOUNTS = (
    ("ChatDemoAlice", "chat-demo-alice@example.invalid"),
    ("ChatDemoBob", "chat-demo-bob@example.invalid"),
)


class ChatDemoSeedError(RuntimeError):
    """Signal an unsafe configuration, identity conflict, or database failure."""


def seed_chat_demo_users(password: object) -> int:
    """Create two verified chat-demo accounts with one configured password.

    This seed is intended only for an explicitly enabled local/demo runtime.
    Local Compose may supply a documented demo-only default; any supplied
    password must satisfy the same policy as a registered account. Existing
    exact demo accounts are left untouched so
    startup never silently resets a password. Any partial username/email
    collision fails closed instead of taking over an ordinary account.

    :param password: Operator-supplied shared password for first-time creation.
    :return: Number of new accounts created (zero or two in normal operation).
    :raises ChatDemoSeedError: For an invalid password, identity collision, or
        persistence failure. The transaction is rolled back on every failure.
    """
    try:
        validated_password = account_service.validate_new_password(
            password,
            password,
        )
    except account_service.PasswordValidationError as exc:
        raise ChatDemoSeedError(
            "CHAT_DEMO_PASSWORD must satisfy the normal account password policy."
        ) from exc

    usernames = tuple(username for username, _ in CHAT_DEMO_ACCOUNTS)
    emails = tuple(email for _, email in CHAT_DEMO_ACCOUNTS)
    existing = User.query.filter(
        or_(User.username.in_(usernames), User.email.in_(emails))
    ).all()
    expected_pairs = set(CHAT_DEMO_ACCOUNTS)
    existing_pairs = {(user.username, user.email) for user in existing}
    if not existing_pairs.issubset(expected_pairs):
        raise ChatDemoSeedError(
            "A reserved chat-demo username or email belongs to another account."
        )

    missing = [pair for pair in CHAT_DEMO_ACCOUNTS if pair not in existing_pairs]
    if not missing:
        return 0
    if existing:
        raise ChatDemoSeedError(
            "The chat-demo account set is incomplete; refusing a partial reseed."
        )

    moment = utc_now()
    accounts = []
    for username, email in missing:
        user = User(
            username=username,
            email=email,
            email_verified_at=moment,
            created_at=moment,
        )
        user.set_password(validated_password)
        accounts.append(user)
    try:
        db.session.add_all(accounts)
        db.session.commit()
    except IntegrityError as exc:
        db.session.rollback()
        concurrent_pairs = {
            (user.username, user.email)
            for user in User.query.filter(
                or_(User.username.in_(usernames), User.email.in_(emails))
            ).all()
        }
        if concurrent_pairs == expected_pairs:
            return 0
        raise ChatDemoSeedError(
            "The chat-demo identities conflicted during startup."
        ) from exc
    except SQLAlchemyError as exc:
        db.session.rollback()
        raise ChatDemoSeedError(
            "The chat-demo users could not be stored."
        ) from exc
    return len(accounts)
