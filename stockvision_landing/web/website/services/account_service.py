"""Account validation, one-use token, and authentication-email helpers."""

from __future__ import annotations

import hashlib
import re
import secrets
from datetime import datetime, timedelta
from urllib.parse import urljoin

from flask import current_app
from sqlalchemy import String, cast, or_, select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from .. import db
from ..chat_models import ChatMessage
from ..models import (
    AccountEmailThrottle,
    AccountToken,
    AdminUser,
    ManagedSymbol,
    NotificationEvent,
    User,
    utc_now,
)
from . import chat_media_service, email_service


VERIFY_EMAIL_PURPOSE = "verify_email"
RESET_PASSWORD_PURPOSE = "reset_password"
ACCOUNT_TOKEN_PURPOSES = frozenset(
    {VERIFY_EMAIL_PURPOSE, RESET_PASSWORD_PURPOSE}
)
ACCOUNT_EMAIL_COOLDOWN = timedelta(minutes=5)
TOKEN_LIFETIMES = {
    VERIFY_EMAIL_PURPOSE: timedelta(hours=24),
    RESET_PASSWORD_PURPOSE: timedelta(hours=1),
}
PASSWORD_PATTERN = re.compile(
    r"^(?=.{8,128}$)(?=.*[a-z])(?=.*[A-Z])(?=.*[0-9])"
    r"(?=.*[^A-Za-z0-9\s])(?!.*\s).+$"
)


class PasswordValidationError(ValueError):
    """Represent one defined new-password validation failure."""

    def __init__(self, code: str, message: str) -> None:
        """Create a password validation error.

        Args:
            code: Stable machine-readable validation code.
            message: Safe human-readable validation explanation.

        Returns:
            None. The initialized exception stores the code and message.
        """
        super().__init__(message)
        self.code = code


class AccountTokenError(ValueError):
    """Represent an invalid, expired, mismatched, or consumed account token."""


class AccountDeletionError(ValueError):
    """Represent one defined account-deletion failure and HTTP status."""

    def __init__(self, message: str, status_code: int) -> None:
        """Create a safe account-deletion error.

        :param message: Human-readable explanation safe for the account owner.
        :param status_code: Defined HTTP response status for the failure.
        :return: Nothing. The initialized exception stores both values.
        """
        super().__init__(message)
        self.status_code = status_code


class AccountDeletionPersistenceError(RuntimeError):
    """Represent a database failure that prevented complete account deletion."""


def delete_user_account(
    user_id: int,
    password: object,
    username_confirmation: object,
) -> None:
    """Permanently delete one authenticated account and its personal data.

    Support requests, forum discussions, and forum comments are deliberately
    retained for team/community continuity. Their nullable owner keys become
    ``NULL`` through database ``ON DELETE SET NULL`` constraints, so the UI can
    label the author as a deleted account without retaining credentials or
    identity fields. Forum reactions also survive with nullable anonymized
    owners, while private quota ledgers and account-specific state are deleted.
    Private conversations, direct messages, and their attachments are removed
    when either participant deletes an account; unlike public forum material,
    private correspondence is not anonymized or retained.  The final
    administrator cannot delete their account because doing so would
    remove all access to the administration center.

    :param user_id: Database identifier of the authenticated account.
    :param password: Current plain-text password supplied for reauthentication.
    :param username_confirmation: Exact public username typed as confirmation.
    :return: Nothing after the account deletion commits.
    :raises AccountDeletionError: With status 400 for invalid text or username
        confirmation, 403 for a wrong password, 404 for a missing account, or
        409 when the account is the final administrator.
    :raises AccountDeletionPersistenceError: If the atomic database operation
        fails; the transaction is rolled back and no image is removed.
    """
    if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id <= 0:
        raise AccountDeletionError("החשבון לא נמצא.", 404)
    if not isinstance(password, str) or not isinstance(
        username_confirmation,
        str,
    ):
        raise AccountDeletionError(
            "הסיסמה ואישור שם המשתמש חייבים להיות טקסט.",
            400,
        )
    if not password or not username_confirmation.strip():
        raise AccountDeletionError(
            "יש להזין סיסמה ואישור של שם המשתמש.",
            400,
        )

    chat_media_to_remove: list[tuple[str | None, str | None]] = []
    try:
        user = User.query.filter_by(id=user_id).with_for_update().first()
        if user is None:
            raise AccountDeletionError("החשבון לא נמצא.", 404)
        if username_confirmation.strip() != user.username:
            raise AccountDeletionError(
                "שם המשתמש שהוזן אינו תואם לחשבון.",
                400,
            )
        if not user.check_password(password):
            raise AccountDeletionError("הסיסמה הנוכחית שגויה.", 403)

        admin_records = (
            AdminUser.query.order_by(AdminUser.id.asc())
            .with_for_update()
            .all()
        )
        is_admin = any(record.user_id == user.id for record in admin_records)
        if is_admin and len(admin_records) <= 1:
            raise AccountDeletionError(
                "לא ניתן למחוק את חשבון המנהל האחרון.",
                409,
            )

        AdminUser.query.filter_by(added_by_user_id=user.id).update(
            {AdminUser.added_by_user_id: None},
            synchronize_session=False,
        )
        ManagedSymbol.query.filter_by(added_by_user_id=user.id).update(
            {ManagedSymbol.added_by_user_id: None},
            synchronize_session=False,
        )
        chat_rows = (
            db.session.query(
                ChatMessage.image_filename,
                ChatMessage.video_filename,
            )
            .filter(
                or_(
                    ChatMessage.sender_id == user.id,
                    ChatMessage.recipient_id == user.id,
                ),
                or_(
                    ChatMessage.image_filename.is_not(None),
                    ChatMessage.video_filename.is_not(None),
                ),
            )
            .all()
        )
        chat_media_to_remove = [
            (row.image_filename, row.video_filename) for row in chat_rows
        ]
        chat_message_ids = select(cast(ChatMessage.id, String)).where(
            or_(
                ChatMessage.sender_id == user.id,
                ChatMessage.recipient_id == user.id,
            )
        )
        NotificationEvent.query.filter(
            NotificationEvent.source_type == "chat_message",
            NotificationEvent.source_id.in_(chat_message_ids),
        ).delete(synchronize_session=False)
        db.session.delete(user)
        db.session.commit()
    except AccountDeletionError:
        db.session.rollback()
        raise
    except SQLAlchemyError as exc:
        db.session.rollback()
        current_app.logger.exception("Account deletion could not be persisted.")
        raise AccountDeletionPersistenceError(
            "The account could not be deleted right now."
        ) from exc
    for image_filename, video_filename in chat_media_to_remove:
        chat_media_service.remove_stored_chat_media(
            image_filename,
            video_filename,
        )


def validate_new_password(password: object, confirmation: object) -> str:
    """Validate and return one new password using the shared account policy.

    Args:
        password: Candidate password supplied by registration or reset.
        confirmation: Repeated candidate password supplied by the user.

    Returns:
        The unchanged validated password.

    Raises:
        PasswordValidationError: If either value is not text, the values differ,
            or the password fails the 8-128 character complexity policy.
    """
    if not isinstance(password, str) or not isinstance(confirmation, str):
        raise PasswordValidationError(
            "unsupported_data_type",
            "הסיסמה ואישור הסיסמה חייבים להיות טקסט.",
        )
    if password != confirmation:
        raise PasswordValidationError(
            "password_mismatch",
            "הסיסמה ואישור הסיסמה אינם תואמים.",
        )
    if not PASSWORD_PATTERN.fullmatch(password):
        raise PasswordValidationError(
            "weak_password",
            "הסיסמה חייבת להכיל 8–128 תווים, כולל אות גדולה, אות קטנה, "
            "מספר ותו מיוחד, ללא רווחים.",
        )
    return password


def hash_account_token(raw_token: str) -> str:
    """Return the SHA-256 digest persisted for one raw account token.

    Args:
        raw_token: High-entropy token delivered only to the user's email.

    Returns:
        Lowercase hexadecimal SHA-256 digest of the raw token.

    Raises:
        TypeError: If the raw token is not text.
    """
    if not isinstance(raw_token, str):
        raise TypeError("raw_token must be a string")
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def account_email_is_on_cooldown(
    user_id: int,
    purpose: str,
    now: datetime | None = None,
) -> bool:
    """Return whether an account email was issued within the last five minutes.

    Args:
        user_id: Database identifier of the account receiving the email.
        purpose: Verification or password-reset token purpose.
        now: Optional deterministic UTC time used by tests.

    Returns:
        True when the latest same-purpose token is still inside the cooldown.

    Raises:
        ValueError: If the supplied token purpose is unsupported.
    """
    _validate_token_purpose(purpose)
    moment = now or utc_now()
    throttle = db.session.get(
        AccountEmailThrottle,
        {"user_id": user_id, "purpose": purpose},
    )
    return bool(throttle is not None and throttle.next_allowed_at > moment)


def acquire_account_email_slot(
    user_id: int,
    purpose: str,
    now: datetime | None = None,
) -> bool:
    """Atomically reserve one account's next five-minute email window.

    Args:
        user_id: Database identifier of the account receiving the email.
        purpose: Verification or password-reset token purpose.
        now: Optional deterministic UTC reservation time used by tests.

    Returns:
        True when this request acquired the slot, otherwise False.

    Raises:
        ValueError: If the supplied token purpose is unsupported.
    """
    _validate_token_purpose(purpose)
    moment = now or utc_now()
    next_allowed_at = moment + ACCOUNT_EMAIL_COOLDOWN
    updated = AccountEmailThrottle.query.filter(
        AccountEmailThrottle.user_id == user_id,
        AccountEmailThrottle.purpose == purpose,
        AccountEmailThrottle.next_allowed_at <= moment,
    ).update(
        {AccountEmailThrottle.next_allowed_at: next_allowed_at},
        synchronize_session=False,
    )
    if updated == 1:
        return True

    try:
        with db.session.begin_nested():
            db.session.add(
                AccountEmailThrottle(
                    user_id=user_id,
                    purpose=purpose,
                    next_allowed_at=next_allowed_at,
                )
            )
            db.session.flush()
    except IntegrityError:
        return False
    return True


def release_account_email_slot(
    user_id: int,
    purpose: str,
    issued_at: datetime,
) -> bool:
    """Release only the cooldown reserved for one failed email attempt.

    Args:
        user_id: Database identifier of the intended email recipient.
        purpose: Verification or password-reset token purpose.
        issued_at: Creation time of the token whose delivery failed.

    Returns:
        True when the matching reservation was removed, otherwise False.

    Raises:
        TypeError: If ``issued_at`` is not a datetime.
        ValueError: If the supplied token purpose is unsupported.
    """
    _validate_token_purpose(purpose)
    if not isinstance(issued_at, datetime):
        raise TypeError("issued_at must be a datetime")
    expected_next_allowed_at = issued_at + ACCOUNT_EMAIL_COOLDOWN
    deleted = AccountEmailThrottle.query.filter(
        AccountEmailThrottle.user_id == user_id,
        AccountEmailThrottle.purpose == purpose,
        AccountEmailThrottle.next_allowed_at == expected_next_allowed_at,
    ).delete(synchronize_session=False)
    return deleted == 1


def issue_account_token(
    user: User,
    purpose: str,
    now: datetime | None = None,
) -> tuple[AccountToken, str] | None:
    """Create one hashed account token unless its email cooldown is active.

    Args:
        user: Persisted user who will receive the raw token by email.
        purpose: Verification or password-reset token purpose.
        now: Optional deterministic UTC creation time used by tests.

    Returns:
        The pending database record and raw token, or None during cooldown.

    Raises:
        ValueError: If the user is not persisted or the purpose is unsupported.
    """
    _validate_token_purpose(purpose)
    if user.id is None:
        raise ValueError("user must be persisted before a token is issued")
    moment = now or utc_now()
    if not acquire_account_email_slot(user.id, purpose, moment):
        return None

    raw_token = secrets.token_urlsafe(32)
    record = AccountToken(
        user_id=user.id,
        purpose=purpose,
        token_digest=hash_account_token(raw_token),
        email_snapshot=user.email.strip().lower(),
        created_at=moment,
        expires_at=moment + TOKEN_LIFETIMES[purpose],
    )
    db.session.add(record)
    return record, raw_token


def find_valid_account_token(
    raw_token: object,
    purpose: str,
    now: datetime | None = None,
) -> AccountToken | None:
    """Return an unused matching token bound to the user's current email.

    Args:
        raw_token: Raw token received from the account-action URL.
        purpose: Verification or password-reset token purpose.
        now: Optional deterministic UTC validation time used by tests.

    Returns:
        The valid token record, or None for every invalid token state.

    Raises:
        ValueError: If the supplied token purpose is unsupported.
    """
    _validate_token_purpose(purpose)
    if not isinstance(raw_token, str) or not raw_token:
        return None
    moment = now or utc_now()
    record = AccountToken.query.filter_by(
        token_digest=hash_account_token(raw_token),
        purpose=purpose,
    ).first()
    if (
        record is None
        or record.used_at is not None
        or record.expires_at <= moment
        or record.user.email.strip().lower() != record.email_snapshot
    ):
        return None
    return record


def consume_account_token(
    raw_token: object,
    purpose: str,
    now: datetime | None = None,
) -> AccountToken:
    """Atomically consume and return one valid account token.

    Args:
        raw_token: Raw token received from the account-action form.
        purpose: Verification or password-reset token purpose.
        now: Optional deterministic UTC consumption time used by tests.

    Returns:
        The token record whose one-use state was atomically consumed.

    Raises:
        AccountTokenError: If the token is invalid, expired, mismatched, used,
            or consumed concurrently by another request.
        ValueError: If the supplied token purpose is unsupported.
    """
    moment = now or utc_now()
    record = find_valid_account_token(raw_token, purpose, moment)
    if record is None:
        raise AccountTokenError("The account link is invalid or has expired.")

    result = db.session.execute(
        update(AccountToken)
        .where(
            AccountToken.id == record.id,
            AccountToken.used_at.is_(None),
            AccountToken.expires_at > moment,
        )
        .values(used_at=moment)
    )
    if result.rowcount != 1:
        raise AccountTokenError("The account link is invalid or has expired.")
    record.used_at = moment
    return record


def invalidate_unused_account_tokens(
    user_id: int,
    purpose: str,
    used_at: datetime | None = None,
) -> int:
    """Mark every other unused token for one user and purpose as consumed.

    Args:
        user_id: Database identifier of the token owner.
        purpose: Verification or password-reset token purpose.
        used_at: Optional deterministic UTC invalidation time used by tests.

    Returns:
        Number of outstanding records marked as used.

    Raises:
        ValueError: If the supplied token purpose is unsupported.
    """
    _validate_token_purpose(purpose)
    moment = used_at or utc_now()
    return AccountToken.query.filter(
        AccountToken.user_id == user_id,
        AccountToken.purpose == purpose,
        AccountToken.used_at.is_(None),
    ).update({AccountToken.used_at: moment}, synchronize_session=False)


def send_verification_email(user: User, raw_token: str) -> None:
    """Send an account-verification link to one registered user.

    Args:
        user: Unverified account receiving the message.
        raw_token: Raw one-use token included only in the verification link.

    Returns:
        None. The configured SMTP service sends the message synchronously.

    Raises:
        email_service.EmailConfigurationError: If public URL or SMTP settings
            are incomplete.
        email_service.EmailDeliveryError: If SMTP delivery fails.
    """
    link = _public_account_url("auth.verify_email", raw_token)
    email_service.send_email(
        recipient=user.email,
        subject="Verify your StockVision email",
        body=(
            f"Hello {user.username},\n\n"
            "Confirm your StockVision email address using this one-use link:\n"
            f"{link}\n\n"
            "The link expires in 24 hours. If you did not create this account, "
            "you can ignore this message."
        ),
    )


def send_password_reset_email(user: User, raw_token: str) -> None:
    """Send a one-use password-reset link to one registered user.

    Args:
        user: Account receiving the password-reset message.
        raw_token: Raw one-use token included only in the reset link.

    Returns:
        None. The configured SMTP service sends the message synchronously.

    Raises:
        email_service.EmailConfigurationError: If public URL or SMTP settings
            are incomplete.
        email_service.EmailDeliveryError: If SMTP delivery fails.
    """
    link = _public_account_url("auth.reset_password", raw_token)
    email_service.send_email(
        recipient=user.email,
        subject="Reset your StockVision password",
        body=(
            f"Hello {user.username},\n\n"
            "Choose a new StockVision password using this one-use link:\n"
            f"{link}\n\n"
            "The link expires in one hour. If you did not request a reset, "
            "you can ignore this message."
        ),
    )


def _public_account_url(endpoint: str, raw_token: str) -> str:
    """Build a trusted external URL for an account email.

    Args:
        endpoint: Flask endpoint receiving the raw account token.
        raw_token: Raw token placed in the generated route path.

    Returns:
        Absolute URL rooted at the configured public application address.

    Raises:
        email_service.EmailConfigurationError: If APP_BASE_URL is absent outside
            the isolated test environment.
    """
    # Account emails are dispatched by a background thread, so there is no
    # active request context for Flask's url_for(). Build only the route path
    # from the application's URL map and combine it with the trusted base URL.
    relative_path = current_app.url_map.bind("localhost").build(
        endpoint,
        {"token": raw_token},
    )
    configured_base = str(current_app.config.get("APP_BASE_URL", "")).strip()
    if not configured_base:
        if not current_app.testing:
            raise email_service.EmailConfigurationError(
                "APP_BASE_URL is required for account email links."
            )
        configured_base = "http://localhost"
    return urljoin(f"{configured_base.rstrip('/')}/", relative_path.lstrip("/"))


def _validate_token_purpose(purpose: str) -> None:
    """Reject account token purposes outside the defined allowlist.

    Args:
        purpose: Candidate account token purpose.

    Returns:
        None when the purpose is supported.

    Raises:
        ValueError: If the purpose is not verification or password reset.
    """
    if purpose not in ACCOUNT_TOKEN_PURPOSES:
        raise ValueError("Unsupported account token purpose.")
