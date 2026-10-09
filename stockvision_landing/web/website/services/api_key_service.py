"""Creation, revocation, and authentication for single-user API keys."""

from __future__ import annotations

import hashlib
import hmac
import secrets

from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from .. import db
from ..models import User, UserApiKey, utc_now


TOKEN_PREFIX = "sv_live_"
VISIBLE_PREFIX_LENGTH = 15


class ApiKeyPersistenceError(RuntimeError):
    """Represent a database failure while changing an API key."""


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_or_replace_key(user_id: int) -> str:
    """Replace the user's one active key and return it exactly once."""
    token = f"{TOKEN_PREFIX}{secrets.token_urlsafe(32)}"
    digest = _digest(token)
    try:
        existing = UserApiKey.query.filter_by(user_id=user_id).with_for_update().first()
        if existing is None:
            existing = UserApiKey(user_id=user_id)
            db.session.add(existing)
        existing.token_digest = digest
        existing.token_prefix = token[:VISIBLE_PREFIX_LENGTH]
        existing.created_at = utc_now()
        existing.last_used_at = None
        db.session.commit()
    except (IntegrityError, SQLAlchemyError) as exc:
        db.session.rollback()
        raise ApiKeyPersistenceError("The API key could not be saved.") from exc
    return token


def revoke_key(user_id: int) -> bool:
    """Delete the user's active key, if one exists."""
    try:
        deleted = UserApiKey.query.filter_by(user_id=user_id).delete()
        db.session.commit()
    except SQLAlchemyError as exc:
        db.session.rollback()
        raise ApiKeyPersistenceError("The API key could not be revoked.") from exc
    return bool(deleted)


def authenticate(token: object) -> User | None:
    """Return the verified owner of a valid bearer token."""
    if not isinstance(token, str) or not token.startswith(TOKEN_PREFIX):
        return None
    if len(token) < 40 or len(token) > 80 or any(char.isspace() for char in token):
        return None
    candidate = _digest(token)
    row = UserApiKey.query.filter_by(token_digest=candidate).first()
    if row is None or not hmac.compare_digest(row.token_digest, candidate):
        return None
    user = db.session.get(User, row.user_id)
    if user is None or user.email_verified_at is None:
        return None
    row.last_used_at = utc_now()
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        return None
    return user
