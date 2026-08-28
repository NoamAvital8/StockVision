from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from website.services import market_content_service


PROJECT_ROOT = Path(__file__).resolve().parents[1]
STYLE_PATH = (
    PROJECT_ROOT
    / "stockvision_landing"
    / "web"
    / "website"
    / "static"
    / "css"
    / "style.css"
)
TEMPLATE_PATH = (
    PROJECT_ROOT
    / "stockvision_landing"
    / "web"
    / "website"
    / "templates"
    / "market_overview.html"
)


def test_market_news_normalization_rejects_unsafe_links() -> None:
    """Only bounded HTTPS provider items reach the market-news template."""
    safe = market_content_service._normalize_news_item(
        {
            "content": {
                "title": "Real market headline",
                "summary": "Provider summary",
                "provider": {"displayName": "Publisher"},
                "clickThroughUrl": {"url": "https://finance.yahoo.com/news/item"},
                "pubDate": "2026-08-26T08:00:00Z",
            }
        }
    )

    assert safe is not None
    assert safe["publisher"] == "Publisher"
    assert market_content_service._normalize_news_item(
        {"title": "Unsafe", "link": "javascript:alert(1)"}
    ) is None


def test_market_overview_has_explicit_unavailable_state_in_tests(client) -> None:
    """Network-disabled tests render 200 without fake market/news values."""
    response = client.get("/market-overview")
    html = response.get_data(as_text=True)

    assert response.status_code == 200
    assert '<h1 class="market-news-title">חדשות</h1>' in html
    assert "News" not in html
    assert "חדשות שוק אחרונות" not in html
    assert "StockVision אינו משנה את תוכן הכותרות" not in html
    assert "מדדי שוק וסיכון" not in html
    assert "market-overview-grid" not in html
    assert "לא מוצגות כותרות דוגמה" in html


def test_market_news_download_sorts_newest_item_first(monkeypatch) -> None:
    """Provider headlines are normalized into newest-first feed order."""

    class FakeSearch:
        def __init__(self, query, news_count, timeout):
            self.news = [
                {
                    "title": "Older headline",
                    "link": "https://finance.yahoo.com/news/older",
                    "providerPublishTime": 1_700_000_000,
                },
                {
                    "title": "Newest headline",
                    "link": "https://finance.yahoo.com/news/newest",
                    "providerPublishTime": 1_800_000_000,
                },
                {
                    "title": "Undated headline",
                    "link": "https://finance.yahoo.com/news/undated",
                },
            ]

    class FakeYFinance:
        Search = FakeSearch

    monkeypatch.setattr(market_content_service, "yf", FakeYFinance)

    items = market_content_service._download_market_news()

    assert [item["title"] for item in items] == [
        "Newest headline",
        "Older headline",
        "Undated headline",
    ]
    assert items[0]["published_at"] == datetime.fromtimestamp(
        1_800_000_000,
        tz=timezone.utc,
    )


def test_market_news_refreshes_on_first_request_after_ttl(app, monkeypatch) -> None:
    """Keep the ten-minute cache request-driven and refresh at its boundary."""
    clock = [100.0]
    downloads: list[float] = []

    def fake_download() -> list[dict[str, object]]:
        downloads.append(clock[0])
        return [
            {
                "title": f"Headline fetched at {clock[0]}",
                "summary": "",
                "publisher": "Provider",
                "url": "https://finance.yahoo.com/news/item",
                "published_at": datetime.now(timezone.utc),
            }
        ]

    market_content_service.clear_market_news_cache()
    monkeypatch.setattr(market_content_service.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(market_content_service, "_download_market_news", fake_download)
    try:
        with app.app_context():
            app.config["MARKET_NEWS_CACHE_TTL_SECONDS"] = "600"
            first = market_content_service.get_market_news_snapshot()
            clock[0] = 699.0
            cached = market_content_service.get_market_news_snapshot()
            clock[0] = 700.0
            refreshed = market_content_service.get_market_news_snapshot()
    finally:
        market_content_service.clear_market_news_cache()

    assert downloads == [100.0, 700.0]
    assert first["cache_hit"] is False
    assert cached["cache_hit"] is True
    assert refreshed["cache_hit"] is False


def test_market_news_template_and_css_use_feed_layout() -> None:
    """Render news as a full-width feed rather than a card grid."""
    template = TEMPLATE_PATH.read_text(encoding="utf-8")
    css = STYLE_PATH.read_text(encoding="utf-8")

    assert "market-news-feed" in template
    assert "market-news-item" in template
    assert "market-news-grid" not in template
    assert ".market-news-feed" in css
    assert "max-width: min(100%, 1040px);" in css
    assert ".market-news-item" in css
