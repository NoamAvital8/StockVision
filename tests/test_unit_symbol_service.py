from __future__ import annotations

import pytest
from flask import Flask

from website import db
from website.models import SymbolCatalog
from website.services import symbol_service as svc


def test_normalize_symbol_strips_and_uppercases():
    assert svc.normalize_symbol("  aapl ") == "AAPL"


def test_normalize_symbol_handles_none():
    assert svc.normalize_symbol(None) == ""


def test_normalize_search_text_strips_and_lowercases() -> None:
    """Search text should be normalized for case-insensitive comparison.

    Returns:
        None. The assertion verifies stripping and lowercase normalization.
    """
    assert svc.normalize_search_text("  Apple INC.  ") == "apple inc."


@pytest.mark.parametrize(
    ("query", "expected_symbols"),
    [
        ("zzaa", ["ZZAA"]),
        ("ALPHA", ["ZZAA"]),
        ("mixed CASE", ["ZZBB"]),
    ],
)
def test_search_symbol_catalog_is_case_insensitive(
    app: Flask,
    query: str,
    expected_symbols: list[str],
) -> None:
    """Symbols and company names should match regardless of input casing.

    Args:
        app: Isolated Flask application that owns the test database.
        query: Mixed-case symbol or company-name text to search for.
        expected_symbols: Canonical symbols expected in the search result.

    Returns:
        None. The assertion verifies case-insensitive catalog matching.
    """
    with app.app_context():
        db.session.add_all(
            [
                SymbolCatalog(
                    symbol="ZZAA",
                    security_name="Example Alpha Holdings",
                    exchange="TEST",
                ),
                SymbolCatalog(
                    symbol="ZZBB",
                    security_name="Mixed Case Industries",
                    exchange="TEST",
                ),
            ]
        )
        db.session.commit()

        matches = svc.search_symbol_catalog(query)

        assert [record.symbol for record in matches] == expected_symbols


def test_search_symbol_catalog_returns_empty_for_blank_input(app: Flask) -> None:
    """Blank search input should not return the entire catalog.

    Args:
        app: Isolated Flask application that owns the test database.

    Returns:
        None. The assertion verifies safe behavior for blank search text.
    """
    with app.app_context():
        assert svc.search_symbol_catalog("   ") == []


@pytest.mark.parametrize("value", ["AAPL", "A", "BRK.B", "BRK-B", "aapl", "A" * 16])
def test_is_valid_symbol_accepts_well_formed_tickers(value):
    assert svc.is_valid_symbol(value) is True


@pytest.mark.parametrize(
    "value",
    ["", "@AAPL", "A" * 17, ".AAPL", "-AAPL", "AA PL"],
)
def test_is_valid_symbol_rejects_malformed_tickers(value):
    assert svc.is_valid_symbol(value) is False


def test_configured_symbols_from_files_combines_txt_and_csv_sources(tmp_path):
    (tmp_path / "stocks.txt").write_text("aapl\nMSFT\n# a comment\n\n", encoding="utf-8")
    (tmp_path / "20_more_symbols.txt").write_text("tsla\ninvalid symbol\n", encoding="utf-8")
    stockdata_dir = tmp_path / "stockdata"
    stockdata_dir.mkdir()
    (stockdata_dir / "goog.csv").write_text("date,open\n", encoding="utf-8")

    symbols = svc.configured_symbols_from_files(tmp_path)

    assert symbols == ["AAPL", "GOOG", "MSFT", "TSLA"]


def test_configured_symbols_from_files_ignores_comment_and_blank_lines(tmp_path):
    (tmp_path / "stocks.txt").write_text("# heading\n\nAAPL\n", encoding="utf-8")

    symbols = svc.configured_symbols_from_files(tmp_path)

    assert symbols == ["AAPL"]


def test_configured_symbols_from_files_returns_empty_list_when_nothing_configured(tmp_path):
    assert svc.configured_symbols_from_files(tmp_path) == []


def test_configured_symbols_from_files_deduplicates_across_sources(tmp_path):
    (tmp_path / "stocks.txt").write_text("AAPL\n", encoding="utf-8")
    stockdata_dir = tmp_path / "stockdata"
    stockdata_dir.mkdir()
    (stockdata_dir / "AAPL.csv").write_text("date,open\n", encoding="utf-8")

    symbols = svc.configured_symbols_from_files(tmp_path)

    assert symbols == ["AAPL"]
