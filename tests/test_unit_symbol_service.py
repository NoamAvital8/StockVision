from __future__ import annotations

import io

import pytest
from flask import Flask

from website import db
from website.models import SymbolCatalog
from website.services import symbol_service as svc


def catalog_record(symbol: str, company_name: str) -> svc.SymbolCatalogRecord:
    """Build one valid normalized catalog record for importer unit tests.

    Args:
        symbol: Canonical test stock symbol.
        company_name: Unique test company name.

    Returns:
        A complete catalog record accepted by the replacement service.
    """
    return {
        "symbol": symbol,
        "security_name": company_name,
        "exchange": "NASDAQ",
        "is_us_listed": True,
        "is_test_issue": False,
        "verification_source": "nasdaq_trader",
    }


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

        # PostgreSQL (unlike the SQLite default used elsewhere in this
        # suite) also loads the real public seed catalog at startup, since
        # seed_public_data_from_sqlite() is a deliberate no-op for the
        # sqlite dialect. "alpha" is a common finance/ETF-naming word, so
        # asserting an exact result set would be fragile against whatever
        # real symbols happen to also contain it (for example "Alpha
        # Architect US Equity ETF"). What this test actually verifies is
        # case-insensitivity: the synthetic row must be found regardless.
        matched_symbols = {record.symbol for record in matches}
        assert set(expected_symbols) <= matched_symbols


def test_search_symbol_catalog_returns_empty_for_blank_input(app: Flask) -> None:
    """Blank search input should not return the entire catalog.

    Args:
        app: Isolated Flask application that owns the test database.

    Returns:
        None. The assertion verifies safe behavior for blank search text.
    """
    with app.app_context():
        assert svc.search_symbol_catalog("   ") == []


def test_validate_symbol_company_pair_accepts_case_insensitive_exact_pair(
    app: Flask,
) -> None:
    """An official pair should match regardless of input letter casing.

    Args:
        app: Isolated Flask application that owns the test database.

    Returns:
        None. The assertion verifies the returned canonical catalog record.
    """
    with app.app_context():
        db.session.add(
            SymbolCatalog(
                symbol="ZZAA",
                security_name="Example Alpha Holdings",
                exchange="NASDAQ",
                verification_source="nasdaq_trader",
            )
        )
        db.session.commit()

        record = svc.validate_symbol_company_pair(
            "zzaa",
            "EXAMPLE ALPHA HOLDINGS",
        )

        assert record.symbol == "ZZAA"
        assert record.security_name == "Example Alpha Holdings"


@pytest.mark.parametrize(
    ("symbol", "company_name", "expected_code"),
    [
        ("", "", "empty_request"),
        ("", "Example Alpha Holdings", "missing_symbol"),
        ("ZZAA", "", "missing_company_name"),
        (123, "Example Alpha Holdings", "unsupported_data_type"),
        ("ZZAA", ["Example Alpha Holdings"], "unsupported_data_type"),
    ],
)
def test_validate_symbol_company_pair_returns_defined_input_errors(
    app: Flask,
    symbol: object,
    company_name: object,
    expected_code: str,
) -> None:
    """Empty, partial, and non-text pairs should have stable error codes.

    Args:
        app: Isolated Flask application that owns the test database.
        symbol: Test symbol input.
        company_name: Test company-name input.
        expected_code: Stable validation code expected from the service.

    Returns:
        None. The assertion verifies the defined validation failure.
    """
    with app.app_context(), pytest.raises(
        svc.SymbolPairValidationError
    ) as error:
        svc.validate_symbol_company_pair(symbol, company_name)

    assert error.value.code == expected_code


@pytest.mark.parametrize(
    ("symbol", "company_name", "expected_code"),
    [
        ("ZZZZ", "Unknown Example Company", "unknown_symbol"),
        ("ZZAA", "Wrong Example Company", "symbol_name_mismatch"),
    ],
)
def test_validate_symbol_company_pair_rejects_pairs_outside_catalog(
    app: Flask,
    symbol: str,
    company_name: str,
    expected_code: str,
) -> None:
    """Only an exact official symbol/company combination should be allowed.

    Args:
        app: Isolated Flask application that owns the test database.
        symbol: Well-formed symbol supplied for validation.
        company_name: Company name supplied for validation.
        expected_code: Stable validation code expected from the service.

    Returns:
        None. The assertion verifies rejection of an unlisted combination.
    """
    with app.app_context():
        db.session.add(
            SymbolCatalog(
                symbol="ZZAA",
                security_name="Example Alpha Holdings",
                exchange="NASDAQ",
                verification_source="nasdaq_trader",
            )
        )
        db.session.commit()

        with pytest.raises(svc.SymbolPairValidationError) as error:
            svc.validate_symbol_company_pair(symbol, company_name)

    assert error.value.code == expected_code


def test_validate_symbol_company_pair_rejects_project_only_seed(
    app: Flask,
) -> None:
    """A legacy project seed must not replace official catalog verification.

    Args:
        app: Isolated Flask application that owns the test database.

    Returns:
        None. The assertion verifies that only downloaded official pairs pass.
    """
    with app.app_context():
        db.session.add(
            SymbolCatalog(
                symbol="ZZAA",
                security_name="ZZAA",
                exchange="PROJECT",
                verification_source="project_config",
            )
        )
        db.session.commit()

        with pytest.raises(svc.SymbolPairValidationError) as error:
            svc.validate_symbol_company_pair("ZZAA", "ZZAA")

    assert error.value.code == "unknown_symbol"


def test_resolve_requested_symbol_uses_exact_primary_us_catalog_record(
    app: Flask,
) -> None:
    """A case-insensitive ticker resolves without a user-supplied company."""
    with app.app_context():
        db.session.add(
            SymbolCatalog(
                symbol="ZZAA",
                security_name="Example Alpha Holdings",
                exchange="NASDAQ",
                verification_source="nasdaq_trader",
            )
        )
        db.session.commit()

        record = svc.resolve_requested_symbol("  zzaa  ")

        assert record.symbol == "ZZAA"
        assert record.security_name == "Example Alpha Holdings"


@pytest.mark.parametrize(
    ("value", "expected_code"),
    [
        (None, "missing_symbol"),
        (123, "unsupported_data_type"),
        ("---", "invalid_symbol"),
        ("ZZZZ", "unknown_symbol"),
    ],
)
def test_resolve_requested_symbol_returns_defined_errors(
    app: Flask,
    value: object,
    expected_code: str,
) -> None:
    """Symbol-only resolution preserves explicit 400/422 error categories."""
    with app.app_context(), pytest.raises(
        svc.SymbolPairValidationError
    ) as error:
        svc.resolve_requested_symbol(value)

    assert error.value.code == expected_code


def test_parse_nasdaq_symbol_directories_returns_non_test_pairs() -> None:
    """Both official schemas should parse while test issues are excluded.

    Args:
        None.

    Returns:
        None. The assertions verify normalized symbols, names, and exchanges.
    """
    nasdaq_content = (
        "Symbol|Security Name|Market Category|Test Issue\n"
        "zzaa|Example Alpha Holdings|Q|N\n"
        "TESTX|Test Security|Q|Y\n"
        "File Creation Time: 0815202612:00||||\n"
    )
    other_content = (
        "ACT Symbol|Security Name|Exchange|Test Issue\n"
        "zzbb|Example Beta Holdings|N|N\n"
    )

    nasdaq_records = svc.parse_nasdaq_symbol_directory(
        nasdaq_content,
        "nasdaq",
    )
    other_records = svc.parse_nasdaq_symbol_directory(other_content, "other")

    assert [(row["symbol"], row["security_name"]) for row in nasdaq_records] == [
        ("ZZAA", "Example Alpha Holdings")
    ]
    assert other_records[0]["symbol"] == "ZZBB"
    assert other_records[0]["exchange"] == "NYSE"


def test_download_catalog_excludes_every_ambiguous_company_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No share class should be selected when an official name is duplicated.

    Args:
        monkeypatch: Pytest helper used to replace the two network responses.

    Returns:
        None. The assertions verify all ambiguous rows are excluded and counted.
    """
    nasdaq_content = (
        "Symbol|Security Name|Market Category|Test Issue\n"
        "ZZAA|Duplicate Holdings|Q|N\n"
        "ZZBB|Unique Holdings|Q|N\n"
    )
    other_content = (
        "ACT Symbol|Security Name|Exchange|Test Issue\n"
        "ZZAC|DUPLICATE HOLDINGS|N|N\n"
    )
    responses = iter(
        [
            io.BytesIO(nasdaq_content.encode("utf-8")),
            io.BytesIO(other_content.encode("utf-8")),
        ]
    )
    monkeypatch.setattr(
        svc.urllib.request,
        "urlopen",
        lambda request, timeout: next(responses),
    )

    records, ambiguous_names, excluded_count = (
        svc.download_nasdaq_symbol_catalog()
    )

    assert [record["symbol"] for record in records] == ["ZZBB"]
    assert ambiguous_names == {"duplicate holdings"}
    assert excluded_count == 2


@pytest.mark.parametrize(
    ("records", "expected_code"),
    [
        (
            [
                catalog_record("ZZAA", "Example Alpha Holdings"),
                catalog_record("zzaa", "Example Beta Holdings"),
            ],
            "duplicate_symbol",
        ),
        (
            [
                catalog_record("ZZAA", "Example Alpha Holdings"),
                catalog_record("ZZBB", "EXAMPLE ALPHA HOLDINGS"),
            ],
            "duplicate_company_name",
        ),
    ],
)
def test_replace_symbol_catalog_returns_defined_duplicate_errors(
    app: Flask,
    records: list[svc.SymbolCatalogRecord],
    expected_code: str,
) -> None:
    """Duplicate symbols and names should fail before any database replacement.

    Args:
        app: Isolated Flask application that owns the test database.
        records: Catalog rows containing one intentional duplicate.
        expected_code: Stable duplicate error code expected from the service.

    Returns:
        None. The assertion verifies a defined uniqueness failure.
    """
    with app.app_context(), pytest.raises(
        svc.SymbolPairValidationError
    ) as error:
        svc.replace_symbol_catalog(records)

    assert error.value.code == expected_code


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
