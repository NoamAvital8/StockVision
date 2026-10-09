"""Authentication, email verification, and password recovery routes."""

from __future__ import annotations

import hashlib
import hmac
import re

from flask import (
    Blueprint,
    Response,
    current_app,
    flash,
    make_response,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask_login import current_user, login_required, login_user, logout_user
from flask_limiter.util import get_remote_address
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from . import db, ip_rate_limit_key, limiter
from .models import User, UserApiKey, utc_now
from .services import (
    account_service,
    api_key_service,
    email_service,
    human_verification_service,
)
from .services.account_email_dispatcher import AccountEmailDispatcher


auth = Blueprint("auth", __name__)
EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
USERNAME_PATTERN = re.compile(r"^[^\W_][\w.-]{2,29}$", re.UNICODE)
SESSION_VERSION_KEY = "stockvision_session_version"
LOGIN_IDENTITY_RATE_LIMIT = "10 per 15 minutes"
REGISTRATION_IDENTITY_RATE_LIMIT = "6 per hour"
ACCOUNT_EMAIL_IDENTITY_RATE_LIMIT = "10 per hour"


def _hashed_submitted_identity_key(field_name: str, namespace: str) -> str:
    """Build a pseudonymous rate-limit key from one submitted form field.

    A keyed digest keeps email addresses and usernames out of the limiter
    backend, logs, and error diagnostics. Missing values remain scoped to the
    request IP so malformed traffic from one source cannot consume a global
    ``missing`` bucket for every visitor.

    Args:
        field_name: Form field whose normalized value identifies the target.
        namespace: Stable route/purpose prefix separating independent limits.

    Returns:
        A namespace plus HMAC digest, or an IP-scoped missing-value key.
    """
    raw_value = request.form.get(field_name, "")
    normalized = (
        raw_value.strip().casefold() if isinstance(raw_value, str) else ""
    )
    if not normalized:
        return f"{namespace}:missing:{ip_rate_limit_key()}"

    secret = current_app.config.get("SECRET_KEY")
    if isinstance(secret, bytes):
        secret_bytes = secret
    elif isinstance(secret, str) and secret:
        secret_bytes = secret.encode("utf-8")
    else:
        raise RuntimeError("SECRET_KEY must be configured for identity limits.")
    digest = hmac.new(
        secret_bytes,
        f"{namespace}\0{normalized}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"{namespace}:{digest}"


def _login_email_rate_limit_key() -> str:
    """Return the pseudonymous email target for a login attempt."""
    return _hashed_submitted_identity_key("email", "auth-login-email")


def _registration_email_rate_limit_key() -> str:
    """Return the pseudonymous email target for a registration attempt."""
    return _hashed_submitted_identity_key("email", "auth-register-email")


def _registration_username_rate_limit_key() -> str:
    """Return the pseudonymous username target for a registration attempt."""
    return _hashed_submitted_identity_key("username", "auth-register-username")


def _resend_email_rate_limit_key() -> str:
    """Return the pseudonymous email target for verification resends."""
    return _hashed_submitted_identity_key("email", "auth-resend-email")


def _forgot_password_email_rate_limit_key() -> str:
    """Return the pseudonymous email target for password-reset requests."""
    return _hashed_submitted_identity_key("email", "auth-forgot-email")


@auth.before_app_request
def enforce_session_version() -> None:
    """Log out sessions created before the user's latest password reset.

    Args:
        None.

    Returns:
        None. A stale authenticated session is cleared in place.
    """
    if not current_user.is_authenticated:
        return
    stored_version = session.get(SESSION_VERSION_KEY, 0)
    if stored_version != current_user.session_version:
        logout_user()
        session.pop(SESSION_VERSION_KEY, None)


@auth.route("/login", methods=["GET", "POST"])
@limiter.limit(
    "5 per minute",
    methods=["POST"],
    key_func=ip_rate_limit_key,
)
@limiter.limit(
    LOGIN_IDENTITY_RATE_LIMIT,
    methods=["POST"],
    key_func=_login_email_rate_limit_key,
)
def login() -> Response:
    """Authenticate a verified user with normalized email credentials.

    Args:
        None. Credentials are read from the submitted form.

    Returns:
        Rendered login form or redirect after successful authentication.
    """
    status_code = 200
    if current_user.is_authenticated:
        return redirect(url_for("views.home"))

    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        if not email:
            status_code = 400
            flash("יש להזין כתובת אימייל.", "error")
        elif not password:
            status_code = 400
            flash("יש להזין סיסמה.", "error")
        else:
            user = User.query.filter_by(email=email).first()
            if user and user.check_password(password):
                if _email_verification_required() and user.email_verified_at is None:
                    flash("יש לאמת את כתובת האימייל לפני ההתחברות.", "error")
                    status_code = 403
                else:
                    login_user(user)
                    session[SESSION_VERSION_KEY] = user.session_version
                    flash("התחברת בהצלחה.", "success")
                    return redirect(url_for("views.home"))
            else:
                status_code = 401
                flash("האימייל או הסיסמה שגויים.", "error")

    return _render_auth_template("login.html", status_code, active_page="login")


@auth.route("/register", methods=["GET", "POST"])
@limiter.limit(
    "3 per hour",
    methods=["POST"],
    key_func=ip_rate_limit_key,
)
@limiter.limit(
    REGISTRATION_IDENTITY_RATE_LIMIT,
    methods=["POST"],
    key_func=_registration_email_rate_limit_key,
)
@limiter.limit(
    REGISTRATION_IDENTITY_RATE_LIMIT,
    methods=["POST"],
    key_func=_registration_username_rate_limit_key,
)
def register() -> Response:
    """Create a human-verified account and require email ownership.

    :return: Rendered registration form with a defined 400/409/503 status, or
        a redirect after the account is safely created.
    """
    status_code = 200
    if current_user.is_authenticated:
        return redirect(url_for("views.home"))

    if request.method == "POST" and _email_delivery_unavailable():
        flash(
            "לא ניתן להשלים הרשמה כרגע: שירות שליחת האימיילים אינו זמין. "
            "נסו שוב מאוחר יותר.",
            "error",
        )
        return _render_registration_template(
            503,
        )

    if request.method == "POST":
        raw_username = request.form.get("username", "")
        raw_email = request.form.get("email", "")
        raw_password = request.form.get("password", "")
        raw_confirmation = request.form.get("confirm_password", "")
        if not all(
            isinstance(value, str)
            for value in (
                raw_username,
                raw_email,
                raw_password,
                raw_confirmation,
            )
        ):
            flash("שדות ההרשמה חייבים להכיל טקסט בלבד.", "error")
            return _render_registration_template(400)

        username = raw_username.strip()
        email = raw_email.strip().lower()
        password = raw_password
        confirm_password = raw_confirmation

        validation_error = _registration_error(
            username,
            email,
            password,
            confirm_password,
        )
        if validation_error is not None:
            message, status_code = validation_error
            flash(message, "error")
        elif human_verification_service.turnstile_is_enabled():
            raw_turnstile_token = request.form.get(
                "cf-turnstile-response",
                "",
            )
            try:
                human_verification_service.verify_turnstile_token(
                    raw_turnstile_token,
                    get_remote_address(),
                )
            except human_verification_service.HumanVerificationRejectedError:
                flash(
                    "יש להשלים את בדיקת האבטחה ולאשר שאינכם רובוט.",
                    "error",
                )
                status_code = 400
            except human_verification_service.HumanVerificationConfigurationError:
                current_app.logger.error(
                    "Turnstile registration verification is misconfigured."
                )
                flash(
                    "לא ניתן להשלים את בדיקת האבטחה כרגע. נסו שוב מאוחר יותר.",
                    "error",
                )
                response = _render_registration_template(503)
                response.headers["Retry-After"] = "5"
                return response
            except human_verification_service.HumanVerificationUnavailableError:
                current_app.logger.warning(
                    "Turnstile registration verification is unavailable."
                )
                flash(
                    "לא ניתן להשלים את בדיקת האבטחה כרגע. נסו שוב מאוחר יותר.",
                    "error",
                )
                response = _render_registration_template(503)
                response.headers["Retry-After"] = "5"
                return response

        if status_code == 200 and User.query.filter(
            func.lower(User.username) == username.casefold()
        ).first():
            status_code = 409
            flash("שם המשתמש כבר קיים במערכת.", "error")
        elif status_code == 200 and User.query.filter_by(email=email).first():
            status_code = 409
            flash("כתובת האימייל כבר קיימת במערכת.", "error")
        elif status_code == 200:
            verification_required = _email_verification_required()
            user = User(
                username=username,
                email=email,
                email_verified_at=None if verification_required else utc_now(),
            )
            user.set_password(password)
            db.session.add(user)
            try:
                db.session.commit()
            except IntegrityError:
                db.session.rollback()
                status_code = 409
                flash("שם המשתמש או כתובת האימייל כבר קיימים במערכת.", "error")
            else:
                if not verification_required:
                    login_user(user)
                    session[SESSION_VERSION_KEY] = user.session_version
                    flash("ההרשמה הושלמה בהצלחה.", "success")
                    return redirect(url_for("views.home"))

                queued = _enqueue_account_email(
                    email,
                    account_service.VERIFY_EMAIL_PURPOSE,
                )
                if queued:
                    flash(
                        "החשבון נוצר ואימייל אימות נשלח. אם אינכם רואים אותו "
                        "בתיבת הדואר הנכנס, בדקו גם בתיקיית הספאם.",
                        "success",
                    )
                else:
                    flash(
                        "החשבון נוצר, אך לא ניתן היה לתזמן אימייל. ניתן לנסות שליחה מחדש.",
                        "error",
                    )
                return redirect(url_for("auth.login"))

    return _render_registration_template(
        status_code,
    )


@auth.route("/resend-verification", methods=["GET", "POST"])
@limiter.limit(
    "3 per hour",
    methods=["POST"],
    key_func=ip_rate_limit_key,
)
@limiter.limit(
    ACCOUNT_EMAIL_IDENTITY_RATE_LIMIT,
    methods=["POST"],
    key_func=_resend_email_rate_limit_key,
)
def resend_verification() -> Response:
    """Send a verification link without revealing whether an account exists.

    Args:
        None. The candidate email is read from the submitted form.

    Returns:
        Resend form for GET, a generic accepted result for a queued POST, or
        HTTP 503 when the server cannot accept an email-delivery event.
    """
    if request.method == "GET":
        return _render_auth_template("resend_verification.html", 200)

    if not email_service.smtp_configuration_is_ready():
        flash(
            "לא ניתן לשלוח אימיילים כרגע. נסו שוב מאוחר יותר.",
            "error",
        )
        return _render_auth_template("resend_verification.html", 503)

    queued = _enqueue_account_email(
        request.form.get("email", ""),
        account_service.VERIFY_EMAIL_PURPOSE,
    )
    if not queued:
        flash(
            "לא ניתן לתזמן את אימייל האימות כרגע. נסו שוב מאוחר יותר.",
            "error",
        )
        return _render_auth_template("resend_verification.html", 503)
    return _generic_email_result("verification")


@auth.route("/verify-email/<token>", methods=["GET", "POST"])
@limiter.limit(
    "10 per minute",
    methods=["POST"],
    key_func=ip_rate_limit_key,
)
def verify_email(token: str) -> Response:
    """Confirm and consume one valid email-verification token.

    Args:
        token: Raw one-use token delivered to the registered email address.

    Returns:
        Confirmation page, invalid-link page, or login redirect after success.
    """
    record = account_service.find_valid_account_token(
        token,
        account_service.VERIFY_EMAIL_PURPOSE,
    )
    if request.method == "GET":
        return _render_auth_template(
            "verify_email.html",
            200 if record is not None else 400,
            token=token,
            token_valid=record is not None,
        )
    if record is None:
        return _render_auth_template(
            "verify_email.html",
            400,
            token=token,
            token_valid=False,
        )

    moment = utc_now()
    try:
        consumed = account_service.consume_account_token(
            token,
            account_service.VERIFY_EMAIL_PURPOSE,
            moment,
        )
    except account_service.AccountTokenError:
        db.session.rollback()
        return _render_auth_template(
            "verify_email.html",
            400,
            token=token,
            token_valid=False,
        )

    consumed.user.email_verified_at = moment
    account_service.invalidate_unused_account_tokens(
        consumed.user_id,
        account_service.VERIFY_EMAIL_PURPOSE,
        moment,
    )
    db.session.commit()
    flash("כתובת האימייל אומתה. כעת ניתן להתחבר.", "success")
    return redirect(url_for("auth.login"))


@auth.route("/forgot-password", methods=["GET", "POST"])
@limiter.limit(
    "3 per 15 minutes",
    methods=["POST"],
    key_func=ip_rate_limit_key,
)
@limiter.limit(
    ACCOUNT_EMAIL_IDENTITY_RATE_LIMIT,
    methods=["POST"],
    key_func=_forgot_password_email_rate_limit_key,
)
def forgot_password() -> Response:
    """Request a password-reset email with a non-enumerating response.

    Args:
        None. The candidate account email is read from the submitted form.

    Returns:
        Request form for GET, a generic accepted result for a queued POST, or
        HTTP 503 when the server cannot accept an email-delivery event.
    """
    if request.method == "GET":
        return _render_auth_template("forgot_password.html", 200)

    if not email_service.smtp_configuration_is_ready():
        flash(
            "לא ניתן לשלוח אימיילים כרגע. נסו שוב מאוחר יותר.",
            "error",
        )
        return _render_auth_template("forgot_password.html", 503)

    queued = _enqueue_account_email(
        request.form.get("email", ""),
        account_service.RESET_PASSWORD_PURPOSE,
    )
    if not queued:
        flash(
            "לא ניתן לתזמן אימייל לשחזור הסיסמה כרגע. נסו שוב מאוחר יותר.",
            "error",
        )
        return _render_auth_template("forgot_password.html", 503)
    return _generic_email_result("reset")


@auth.route("/reset-password/<token>", methods=["GET", "POST"])
@limiter.limit(
    "5 per 15 minutes",
    methods=["POST"],
    key_func=ip_rate_limit_key,
)
def reset_password(token: str) -> Response:
    """Validate a one-use token and replace its user's password.

    Args:
        token: Raw one-use token delivered to the account email address.

    Returns:
        Password form, invalid-link page, or login redirect after success.
    """
    record = account_service.find_valid_account_token(
        token,
        account_service.RESET_PASSWORD_PURPOSE,
    )
    if record is None:
        return _render_auth_template(
            "reset_password.html",
            400,
            token=token,
            token_valid=False,
        )
    if request.method == "GET":
        return _render_auth_template(
            "reset_password.html",
            200,
            token=token,
            token_valid=True,
        )

    password = request.form.get("password", "")
    confirmation = request.form.get("confirm_password", "")
    try:
        validated_password = account_service.validate_new_password(
            password,
            confirmation,
        )
    except account_service.PasswordValidationError as exc:
        flash(str(exc), "error")
        return _render_auth_template(
            "reset_password.html",
            400,
            token=token,
            token_valid=True,
        )

    moment = utc_now()
    try:
        consumed = account_service.consume_account_token(
            token,
            account_service.RESET_PASSWORD_PURPOSE,
            moment,
        )
    except account_service.AccountTokenError:
        db.session.rollback()
        return _render_auth_template(
            "reset_password.html",
            400,
            token=token,
            token_valid=False,
        )

    user = consumed.user
    user.set_password(validated_password)
    user.session_version += 1
    if user.email_verified_at is None:
        user.email_verified_at = moment
    account_service.invalidate_unused_account_tokens(
        user.id,
        account_service.RESET_PASSWORD_PURPOSE,
        moment,
    )
    db.session.commit()

    if current_user.is_authenticated and current_user.id == user.id:
        logout_user()
        session.pop(SESSION_VERSION_KEY, None)
    flash("הסיסמה עודכנה. ניתן להתחבר עם הסיסמה החדשה.", "success")
    return redirect(url_for("auth.login"))


@auth.route("/logout", methods=["POST"])
@limiter.limit("10 per minute")
@limiter.limit("100 per minute", key_func=ip_rate_limit_key)
def logout() -> Response:
    """Clear the current login and its stored session version.

    Args:
        None.

    Returns:
        Redirect to the home page after local session cleanup.
    """
    logout_user()
    session.pop(SESSION_VERSION_KEY, None)
    flash("התנתקת בהצלחה.", "success")
    return redirect(url_for("views.home"))


@auth.route("/account", methods=["GET"])
@login_required
def account() -> Response:
    """Render the authenticated user's account-management page.

    :return: A private, no-store page containing the permanent deletion form.
    """
    return _render_account_template(200)


def _render_account_template(status_code: int, **context: object) -> Response:
    """Render account controls while preserving current API-key state."""
    return _render_auth_template(
        "account.html",
        status_code,
        active_page="account",
        api_key=UserApiKey.query.filter_by(user_id=current_user.id).first(),
        **context,
    )


@auth.post("/account/api-key")
@login_required
@limiter.limit("5 per hour")
@limiter.limit("20 per hour", key_func=ip_rate_limit_key)
def create_api_key() -> Response:
    """Create or rotate the user's single API key and reveal it once."""
    try:
        token = api_key_service.create_or_replace_key(current_user.id)
    except api_key_service.ApiKeyPersistenceError:
        flash("לא ניתן ליצור מפתח API כרגע. נסו שוב מאוחר יותר.", "error")
        response = redirect(url_for("auth.account"))
        response.status_code = 303
        response.headers["Retry-After"] = "5"
        return response
    return _render_account_template(
        201,
        newly_generated_api_key=token,
    )


@auth.post("/account/api-key/revoke")
@login_required
@limiter.limit("5 per hour")
@limiter.limit("20 per hour", key_func=ip_rate_limit_key)
def revoke_api_key() -> Response:
    """Immediately revoke the user's active API key."""
    try:
        removed = api_key_service.revoke_key(current_user.id)
    except api_key_service.ApiKeyPersistenceError:
        flash("לא ניתן לבטל את מפתח ה-API כרגע. נסו שוב מאוחר יותר.", "error")
        response = redirect(url_for("auth.account"))
        response.headers["Retry-After"] = "5"
        return response
    flash(
        "מפתח ה-API בוטל." if removed else "אין מפתח API פעיל.",
        "success",
    )
    return redirect(url_for("auth.account"))


@auth.route("/account/delete", methods=["POST"])
@login_required
@limiter.limit("3 per hour")
@limiter.limit("20 per hour", key_func=ip_rate_limit_key)
def delete_account() -> Response:
    """Permanently delete the authenticated account after reauthentication.

    Support records and forum contributions survive with no user link so the
    team and community keep their history. Credentials and other personal data
    are removed. Each validation or persistence failure returns a defined
    status and leaves the authenticated account unchanged.

    :return: Home-page redirect after success, or the account page with status
        400, 403, 404, 409, or 503 after a defined failure.
    """
    if "password" in request.files or "confirm_username" in request.files:
        flash("יש להזין סיסמה ושם משתמש כטקסט בלבד.", "error")
        return _render_account_template(400)

    user_id = current_user.id
    try:
        account_service.delete_user_account(
            user_id,
            request.form.get("password", ""),
            request.form.get("confirm_username", ""),
        )
    except account_service.AccountDeletionError as exc:
        flash(str(exc), "error")
        return _render_account_template(exc.status_code)
    except account_service.AccountDeletionPersistenceError:
        flash("לא ניתן למחוק את החשבון כרגע. נסו שוב מאוחר יותר.", "error")
        response = _render_account_template(503)
        response.headers["Retry-After"] = "5"
        return response

    logout_user()
    session.pop(SESSION_VERSION_KEY, None)
    flash("החשבון נמחק לצמיתות.", "success")
    return redirect(url_for("views.home"))


def _registration_error(
    username: str,
    email: str,
    password: str,
    confirmation: str,
) -> tuple[str, int] | None:
    """Return the first registration validation error, if one exists.

    Args:
        username: Submitted public username.
        email: Submitted normalized email address.
        password: Submitted candidate password.
        confirmation: Submitted repeated password.

    Returns:
        Human-readable message and HTTP status, or None for valid input.
    """
    if not username:
        return "יש להזין שם משתמש.", 400
    if not USERNAME_PATTERN.fullmatch(username):
        return (
            "שם המשתמש חייב להכיל 3-30 אותיות, מספרים, נקודות, מקפים או קווים תחתונים.",
            400,
        )
    if not email:
        return "יש להזין כתובת אימייל.", 400
    if not EMAIL_PATTERN.fullmatch(email):
        return "יש להזין כתובת אימייל תקינה.", 400
    if not password:
        return "יש להזין סיסמה.", 400
    if not confirmation:
        return "יש לאשר את הסיסמה.", 400
    try:
        account_service.validate_new_password(password, confirmation)
    except account_service.PasswordValidationError as exc:
        return str(exc), 400
    return None


def _email_verification_required() -> bool:
    """Return whether registrations require verified email ownership.

    Args:
        None.

    Returns:
        Configured boolean, defaulting to enabled outside tests.
    """
    configured = current_app.config.get(
        "EMAIL_VERIFICATION_REQUIRED",
        not current_app.testing,
    )
    if isinstance(configured, str):
        return configured.strip().lower() in {"1", "true", "yes", "on"}
    return bool(configured)


def _email_delivery_unavailable() -> bool:
    """Return whether registration would need to send email it cannot
    deliver. Checked before creating an account, so a broken SMTP
    configuration refuses registration outright instead of creating an
    account nobody can ever verify: the dispatcher deletes the
    verification token and only logs a warning on a failed send, so
    without this check nothing visible would ever tell the new user why,
    and no resend attempt could succeed either. Whether SMTP is configured
    is a server-wide fact, not tied to any one email address, so refusing
    here does not leak whether a specific account exists.
    :return: True when EMAIL_VERIFICATION_REQUIRED is on but SMTP is not
        fully configured. Registration does not need this when
        verification is off, since it never queues an email in that case.
    """
    return _email_verification_required() and not email_service.smtp_configuration_is_ready()


def _enqueue_account_email(
    email: str,
    purpose: str,
) -> bool:
    """Publish one token-free account-email event to the app dispatcher.

    Args:
        email: Candidate account email supplied by the current form.
        purpose: Verification or password-reset email purpose.

    Returns:
        True when the bounded dispatcher queue accepted the event.

    Raises:
        RuntimeError: If the application dispatcher was not initialized.
    """
    dispatcher = current_app.extensions.get("account_email_dispatcher")
    if not isinstance(dispatcher, AccountEmailDispatcher):
        raise RuntimeError("Account email dispatcher is not initialized.")
    return dispatcher.enqueue(email, purpose)


def _generic_email_result(mode: str) -> Response:
    """Render a response that does not reveal account existence.

    Args:
        mode: Either ``verification`` or ``reset`` for display-only wording.

    Returns:
        HTTP 200 generic account-email result page.
    """
    return _render_auth_template("auth_email_sent.html", 200, mode=mode)


def _render_auth_template(
    template_name: str,
    status_code: int,
    **context: object,
) -> Response:
    """Render an authentication page with token-safe cache headers.

    Args:
        template_name: Jinja template file to render.
        status_code: HTTP status assigned to the response.
        **context: Template values needed by the selected page.

    Returns:
        Rendered Flask response with no-store and no-referrer protections.
    """
    response = make_response(render_template(template_name, **context), status_code)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def _render_registration_template(status_code: int) -> Response:
    """Render registration with the current Turnstile widget configuration.

    :param status_code: Defined HTTP status assigned to the rendered page.
    :return: Registration response with public widget settings only; the secret
        key is never placed in template context.
    """
    turnstile_enabled = human_verification_service.turnstile_is_enabled()
    site_key = human_verification_service.turnstile_site_key()
    expected_action = human_verification_service.turnstile_expected_action()
    configuration_ready = (
        human_verification_service.turnstile_configuration_is_ready()
    )
    return _render_auth_template(
        "register.html",
        status_code,
        active_page="register",
        turnstile_enabled=turnstile_enabled,
        turnstile_site_key=site_key,
        turnstile_expected_action=expected_action,
        turnstile_widget_ready=bool(turnstile_enabled and configuration_ready),
    )
