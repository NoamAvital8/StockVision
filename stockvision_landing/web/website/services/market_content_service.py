"""Cached, fail-soft market-news content for the proposal overview page."""

from __future__ import annotations

import copy
import threading
import time
from datetime import datetime, timezone
from typing import Mapping
from urllib.parse import urlsplit

from flask import current_app, has_app_context

try:
    import yfinance as yf
except ImportError:  # pragma: no cover - runtime requirements install it
    yf = None


NEWS_CACHE_TTL_SECONDS = 10 * 60
NEWS_FAILURE_RETRY_SECONDS = 60
NEWS_MAX_STALE_SECONDS = 6 * 60 * 60
NEWS_ITEM_LIMIT = 8
_CACHE_LOCK = threading.Lock()
_cached_snapshot: dict[str, object] | None = None
_cached_success_monotonic: float | None = None
_retry_after_monotonic = 0.0


class MarketNewsUnavailableError(RuntimeError):
    """Raised when the provider has no safely renderable market headlines."""


def unavailable_market_news_snapshot() -> dict[str, object]:
    """Return an explicit news-unavailable contract with no fake items."""
    return {
        "state": "unavailable",
        "provider": "Yahoo Finance",
        "notice": "חדשות השוק אינן זמינות כרגע. נסו שוב מאוחר יותר.",
        "items": [],
        "fetched_at": None,
        "cache_hit": False,
    }


def get_market_news_snapshot() -> dict[str, object]:
    """Return cached real news, bounded stale news, or unavailable state.

    :return: Detached template dictionary containing at most eight sanitized
        provider items. A provider failure never creates example headlines.
    """
    global _cached_snapshot
    global _cached_success_monotonic
    global _retry_after_monotonic

    now = time.monotonic()
    fresh = _fresh_cache(now)
    if fresh is not None:
        return fresh
    with _CACHE_LOCK:
        now = time.monotonic()
        fresh = _fresh_cache(now)
        if fresh is not None:
            return fresh
        if now < _retry_after_monotonic:
            return _fallback(now)
        try:
            items = _download_market_news()
        except Exception as exc:
            _retry_after_monotonic = now + NEWS_FAILURE_RETRY_SECONDS
            if has_app_context():
                current_app.logger.warning(
                    "Market-news refresh failed: %s",
                    type(exc).__name__,
                )
            return _fallback(now)
        snapshot = {
            "state": "fresh",
            "provider": "Yahoo Finance",
            "notice": None,
            "items": items,
            "fetched_at": datetime.now(timezone.utc).isoformat(),
            "cache_hit": False,
        }
        _cached_snapshot = copy.deepcopy(snapshot)
        _cached_success_monotonic = now
        _retry_after_monotonic = now
        return copy.deepcopy(snapshot)


def clear_market_news_cache() -> None:
    """Clear process-local news state for deterministic tests and operations."""
    global _cached_snapshot
    global _cached_success_monotonic
    global _retry_after_monotonic
    with _CACHE_LOCK:
        _cached_snapshot = None
        _cached_success_monotonic = None
        _retry_after_monotonic = 0.0


def _configured_ttl() -> int:
    """Return a validated one-second to one-day cache duration."""
    configured: object = NEWS_CACHE_TTL_SECONDS
    if has_app_context():
        configured = current_app.config.get(
            "MARKET_NEWS_CACHE_TTL_SECONDS",
            NEWS_CACHE_TTL_SECONDS,
        )
    if isinstance(configured, int) and not isinstance(configured, bool):
        parsed = configured
    elif isinstance(configured, str) and configured.strip().isdecimal():
        parsed = int(configured.strip())
    else:
        parsed = NEWS_CACHE_TTL_SECONDS
    return parsed if 1 <= parsed <= 86_400 else NEWS_CACHE_TTL_SECONDS


def _fresh_cache(now: float) -> dict[str, object] | None:
    """Return a detached fresh cache entry or ``None`` when expired."""
    if _cached_snapshot is None or _cached_success_monotonic is None:
        return None
    if now - _cached_success_monotonic >= _configured_ttl():
        return None
    snapshot = copy.deepcopy(_cached_snapshot)
    snapshot["cache_hit"] = True
    return snapshot


def _fallback(now: float) -> dict[str, object]:
    """Return bounded stale real headlines or an unavailable contract."""
    if _cached_snapshot is None or _cached_success_monotonic is None:
        return unavailable_market_news_snapshot()
    if now - _cached_success_monotonic > NEWS_MAX_STALE_SECONDS:
        return unavailable_market_news_snapshot()
    snapshot = copy.deepcopy(_cached_snapshot)
    snapshot["state"] = "stale"
    snapshot["cache_hit"] = True
    snapshot["notice"] = "עדכון החדשות נכשל זמנית; מוצגות הכותרות האמיתיות האחרונות שנשמרו."
    return snapshot


def _download_market_news() -> list[dict[str, object]]:
    """Fetch and sanitize a bounded Yahoo Finance news search result."""
    if yf is None:
        raise MarketNewsUnavailableError("yfinance is not installed.")
    search = yf.Search(
        "US stock market",
        news_count=NEWS_ITEM_LIMIT,
        timeout=10,
    )
    raw_items = getattr(search, "news", None)
    if not isinstance(raw_items, list):
        raise MarketNewsUnavailableError("Yahoo Finance returned malformed news.")
    items = [item for raw in raw_items if (item := _normalize_news_item(raw))]
    if not items:
        raise MarketNewsUnavailableError("Yahoo Finance returned no safe headlines.")
    return sorted(
        items,
        key=lambda item: item["published_at"] or datetime.min.replace(
            tzinfo=timezone.utc,
        ),
        reverse=True,
    )[:NEWS_ITEM_LIMIT]


def _normalize_news_item(raw: object) -> dict[str, object] | None:
    """Normalize current and legacy yfinance item shapes to safe plain data."""
    if not isinstance(raw, Mapping):
        return None
    content = raw.get("content")
    source = content if isinstance(content, Mapping) else raw
    title = _bounded_text(source.get("title"), 240)
    summary = _bounded_text(
        source.get("summary") or source.get("description"),
        600,
    )
    provider = source.get("provider")
    if isinstance(provider, Mapping):
        publisher = _bounded_text(provider.get("displayName"), 120)
    else:
        publisher = _bounded_text(
            source.get("publisher") or raw.get("publisher"),
            120,
        )
    url_value: object = (
        source.get("clickThroughUrl")
        or source.get("canonicalUrl")
        or source.get("link")
        or raw.get("link")
    )
    if isinstance(url_value, Mapping):
        url_value = url_value.get("url")
    url = _safe_https_url(url_value)
    if title is None or url is None:
        return None
    published = source.get("pubDate") or source.get("providerPublishTime")
    if published is None:
        published = raw.get("providerPublishTime")
    return {
        "title": title,
        "summary": summary or "",
        "publisher": publisher or "Yahoo Finance",
        "url": url,
        "published_at": _normalized_timestamp(published),
    }


def _bounded_text(value: object, maximum: int) -> str | None:
    """Return compact plain text within ``maximum`` characters."""
    if not isinstance(value, str):
        return None
    normalized = " ".join(value.split()).strip()
    if not normalized:
        return None
    return normalized[:maximum]


def _safe_https_url(value: object) -> str | None:
    """Allow only bounded absolute HTTPS links without embedded credentials."""
    if not isinstance(value, str) or len(value) > 2048:
        return None
    parsed = urlsplit(value.strip())
    if (
        parsed.scheme.lower() != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
    ):
        return None
    return parsed.geturl()


def _normalized_timestamp(value: object) -> datetime | None:
    """Normalize provider ISO/epoch time to an aware UTC datetime."""
    try:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            moment = datetime.fromtimestamp(float(value), tz=timezone.utc)
        elif isinstance(value, str):
            moment = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=timezone.utc)
            moment = moment.astimezone(timezone.utc)
        else:
            return None
    except (OverflowError, OSError, ValueError):
        return None
    return moment
