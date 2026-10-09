"""Bearer-authenticated, versioned API endpoints."""

from __future__ import annotations

import hashlib

from flask import Blueprint, Response, jsonify, request

from . import csrf, ip_rate_limit_key, limiter
from .services import api_key_service, chat_service


api = Blueprint("api", __name__, url_prefix="/api/v1")


def _bearer_token() -> str | None:
    header = request.headers.get("Authorization", "")
    scheme, separator, token = header.partition(" ")
    if not separator or scheme.casefold() != "bearer" or not token.strip():
        return None
    normalized = token.strip()
    if any(char.isspace() for char in normalized):
        return None
    return normalized


def _api_rate_limit_key() -> str:
    token = _bearer_token()
    if token is None:
        return f"api-invalid:{ip_rate_limit_key()}"
    return "api-key:" + hashlib.sha256(token.encode("utf-8")).hexdigest()


def _error(code: str, message: str, status: int) -> tuple[Response, int]:
    return jsonify({"error": code, "message": message}), status


@api.post("/messages")
@csrf.exempt
@limiter.limit("30 per minute", key_func=_api_rate_limit_key)
@limiter.limit("100 per hour", key_func=_api_rate_limit_key)
@limiter.limit("150 per minute", key_func=ip_rate_limit_key)
@limiter.limit("500 per hour", key_func=ip_rate_limit_key)
def send_message() -> tuple[Response, int] | Response:
    """Send one text-only direct message using a user's active API key."""
    token = _bearer_token()
    user = api_key_service.authenticate(token)
    if user is None:
        response, status = _error(
            "invalid_api_key", "A valid Bearer API key is required.", 401
        )
        response.headers["WWW-Authenticate"] = "Bearer"
        return response, status
    if not request.is_json:
        return _error("invalid_content_type", "Content-Type must be application/json.", 415)
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return _error("invalid_json", "The request body must be a JSON object.", 400)
    allowed = {"recipient", "message", "idempotency_key"}
    if set(payload) - allowed:
        return _error("unknown_fields", "The request contains unsupported fields.", 400)
    try:
        recipient = chat_service.verified_recipient_by_username(
            payload.get("recipient"), user.id
        )
        existing = chat_service.existing_idempotent_message(
            user.id,
            recipient.id,
            payload.get("message"),
            payload.get("idempotency_key"),
        )
        if existing is not None:
            message, created = existing, False
        else:
            chat_service.precheck_daily_quota(user.id)
            message, created = chat_service.send_message(
                sender_id=user.id,
                recipient_id=recipient.id,
                body=payload.get("message"),
                client_token=payload.get("idempotency_key"),
            )
    except chat_service.ChatNotFoundError as exc:
        return _error(exc.code, str(exc), exc.status_code)
    except chat_service.ChatDomainError as exc:
        response, status = _error(exc.code, str(exc), exc.status_code)
        if exc.retry_after_seconds is not None:
            response.headers["Retry-After"] = str(exc.retry_after_seconds)
        return response, status
    except chat_service.ChatPersistenceError:
        response, status = _error(
            "chat_unavailable", "The message could not be saved right now.", 503
        )
        response.headers["Retry-After"] = "5"
        return response, status
    response = jsonify(
        {
            "created": created,
            "message": {
                "id": message.id,
                "recipient": recipient.username,
                "body": message.body,
                "created_at": message.created_at.isoformat() + "Z",
                "expires_at": (
                    message.expires_at.isoformat() + "Z"
                    if message.expires_at is not None
                    else None
                ),
            },
        }
    )
    response.status_code = 201 if created else 200
    response.headers["Cache-Control"] = "private, no-store, max-age=0"
    return response
