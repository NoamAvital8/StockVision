import csv
import io
import re
import urllib.request
from collections import Counter
from pathlib import Path
from typing import TypedDict

from sqlalchemy import func, inspect, or_, text

from . import live_prediction_service
from . import notification_service
from .. import db
from ..models import (
    ManagedSymbol,
    SymbolCatalog,
    SymbolRequest,
    Watchlist,
    utc_now,
)

try:
    import yfinance as yf
except ImportError:  # pragma: no cover - dependency failure is handled at runtime
    yf = None


SYMBOL_PATTERN = re.compile(r"^[A-Z0-9][A-Z0-9.-]{0,15}$")
NASDAQ_LISTED_URL = (
    "https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt"
)
OTHER_LISTED_URL = (
    "https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt"
)
EXCHANGE_NAMES = {
    "A": "NYSE American",
    "N": "NYSE",
    "P": "NYSE Arca",
    "V": "IEX",
    "Z": "Cboe BZX",
}


class SymbolCatalogRecord(TypedDict):
    """Represent one normalized row downloaded from Nasdaq Trader."""

    symbol: str
    security_name: str
    exchange: str
    is_us_listed: bool
    is_test_issue: bool
    verification_source: str


class SymbolPairValidationError(ValueError):
    """Represent one defined symbol/company validation failure."""

    def __init__(self, code: str, message: str) -> None:
        """Create a validation error with a stable machine-readable code.

        Args:
            code: Stable error code that tests and HTTP routes can inspect.
            message: Human-readable explanation safe to return to a client.

        Returns:
            None. The initialized exception stores the code and message.
        """
        super().__init__(message)
        self.code = code


class SymbolVerificationUnavailable(RuntimeError):
    """Raised when the external market-data provider cannot verify a symbol."""


def ensure_symbol_catalog_indexes() -> None:
    """Create missing symbol-catalog indexes for new and existing databases.

    Returns:
        None. The configured database schema is updated in place when needed.
    """
    index_statements = (
        "CREATE UNIQUE INDEX IF NOT EXISTS "
        "uq_symbol_catalog_symbol_lower "
        "ON symbol_catalog (lower(symbol))",
        "CREATE UNIQUE INDEX IF NOT EXISTS "
        "uq_symbol_catalog_security_name_lower "
        "ON symbol_catalog (lower(security_name))",
    )
    for statement in index_statements:
        db.session.execute(text(statement))
    db.session.commit()


def ensure_symbol_request_company_name_column() -> None:
    """Add and backfill the request company-name column in an existing database.

    Args:
        None.

    Returns:
        None. An old SQLite database is migrated in place when the column is
        missing; a current database is left unchanged.
    """
    columns = {
        column["name"]
        for column in inspect(db.engine).get_columns("symbol_request")
    }
    if "company_name" in columns:
        return

    db.session.execute(
        text(
            "ALTER TABLE symbol_request ADD COLUMN company_name "
            "VARCHAR(255) NOT NULL DEFAULT ''"
        )
    )
    db.session.execute(
        text(
            "UPDATE symbol_request "
            "SET company_name = COALESCE("
            "(SELECT security_name FROM symbol_catalog "
            "WHERE symbol_catalog.symbol = symbol_request.symbol), "
            "symbol"
            ") "
            "WHERE company_name = ''"
        )
    )
    db.session.commit()


def normalize_symbol(value: object | None) -> str:
    """Return a stripped canonical uppercase stock symbol.

    Args:
        value: Raw symbol value supplied by a user, file, or database record.

    Returns:
        The normalized uppercase symbol, or an empty string for no value.
    """
    return str(value or "").strip().upper()


def normalize_search_text(value: object | None) -> str:
    """Return lowercase text for case-insensitive catalog searching.

    Args:
        value: Raw symbol or company-name search text supplied by a user.

    Returns:
        Stripped lowercase search text, or an empty string for no value.
    """
    return str(value or "").strip().lower()


def search_symbol_catalog(value: object | None) -> list[SymbolCatalog]:
    """Search symbols and company names using case-insensitive comparison.

    Symbols remain stored and returned in canonical uppercase form. Company
    names retain their display formatting; only comparisons use lowercase text.

    Args:
        value: Complete or partial symbol or company name to search for.

    Returns:
        Catalog records ordered by canonical symbol, or an empty list when the
        normalized search text is empty.
    """
    search_text = normalize_search_text(value)
    if not search_text:
        return []

    return (
        SymbolCatalog.query.filter(
            or_(
                func.lower(SymbolCatalog.symbol).contains(
                    search_text,
                    autoescape=True,
                ),
                func.lower(SymbolCatalog.security_name).contains(
                    search_text,
                    autoescape=True,
                ),
            )
        )
        .order_by(SymbolCatalog.symbol.asc())
        .all()
    )


def company_names_for_symbols(symbols: list[str]) -> dict[str, str]:
    """Return the catalog company name for each requested canonical symbol.

    Args:
        symbols: Canonical stock symbols whose display names are needed.

    Returns:
        A dictionary mapping each catalog symbol to its company name.
    """
    if not symbols:
        return {}
    rows = SymbolCatalog.query.filter(SymbolCatalog.symbol.in_(symbols)).all()
    return {row.symbol: row.security_name for row in rows}


def validate_symbol_company_pair(
    symbol_value: object | None,
    company_name_value: object | None,
) -> SymbolCatalog:
    """Validate an exact symbol/company pair against the local official catalog.

    Symbol input is case-insensitive and company-name comparison is also
    case-insensitive. The stored catalog formatting is returned unchanged.

    Args:
        symbol_value: Stock symbol supplied by a user or administrator.
        company_name_value: Company name supplied with the stock symbol.

    Returns:
        The eligible catalog record matching both supplied values.

    Raises:
        SymbolPairValidationError: If a value has the wrong type, either value
        is empty, the symbol is malformed or unknown, or the pair is invalid.
    """
    supplied_values = (symbol_value, company_name_value)
    if any(value is not None and not isinstance(value, str) for value in supplied_values):
        raise SymbolPairValidationError(
            "unsupported_data_type",
            "Symbol and company name must be text values.",
        )

    symbol = normalize_symbol(symbol_value)
    company_name = str(company_name_value or "").strip()
    if not symbol and not company_name:
        raise SymbolPairValidationError(
            "empty_request",
            "A stock symbol and company name are required.",
        )
    if not symbol:
        raise SymbolPairValidationError(
            "missing_symbol",
            "A stock symbol is required.",
        )
    if not company_name:
        raise SymbolPairValidationError(
            "missing_company_name",
            "A company name is required.",
        )
    if not is_valid_symbol(symbol):
        raise SymbolPairValidationError(
            "invalid_symbol",
            "A valid stock symbol is required.",
        )

    record = get_eligible_catalog_symbol(symbol)
    if record is None:
        raise SymbolPairValidationError(
            "unknown_symbol",
            f"{symbol} is not in the supported US symbol catalog.",
        )
    if normalize_search_text(record.security_name) != normalize_search_text(
        company_name
    ):
        raise SymbolPairValidationError(
            "symbol_name_mismatch",
            "The company name does not match the supplied stock symbol.",
        )
    return record


def resolve_requested_symbol(symbol_value: object | None) -> SymbolCatalog:
    """Resolve one ticker to its canonical primary US-listed security.

    The official Nasdaq Trader catalog contains one primary US listing for an
    exact ticker. This avoids asking users to disambiguate similarly named
    companies or same-text tickers from foreign exchanges.

    Args:
        symbol_value: Stock symbol supplied by an authenticated user.

    Returns:
        The eligible canonical catalog row for that exact ticker.

    Raises:
        SymbolPairValidationError: If the input is non-text, empty, malformed,
            a test/project-only record, or absent from the official US catalog.
    """
    if symbol_value is not None and not isinstance(symbol_value, str):
        raise SymbolPairValidationError(
            "unsupported_data_type",
            "The stock symbol must be a text value.",
        )
    symbol = normalize_symbol(symbol_value)
    if not symbol:
        raise SymbolPairValidationError(
            "missing_symbol",
            "A stock symbol is required.",
        )
    if not is_valid_symbol(symbol):
        raise SymbolPairValidationError(
            "invalid_symbol",
            "A valid stock symbol is required.",
        )
    record = get_eligible_catalog_symbol(symbol)
    if record is None:
        raise SymbolPairValidationError(
            "unknown_symbol",
            f"{symbol} is not in the supported US symbol catalog.",
        )
    return record


def parse_nasdaq_symbol_directory(
    content: str,
    directory_name: str,
) -> list[SymbolCatalogRecord]:
    """Parse one official pipe-delimited Nasdaq Trader symbol directory.

    Args:
        content: Text downloaded from an official Nasdaq Trader directory.
        directory_name: Either ``nasdaq`` or ``other``, identifying its schema.

    Returns:
        Normalized, eligible, non-test US symbol/company records.

    Raises:
        ValueError: If the directory name is unsupported or required columns
        are absent from the downloaded content.
    """
    directory_key = directory_name.strip().lower()
    if directory_key == "nasdaq":
        symbol_column = "Symbol"
        default_exchange = "NASDAQ"
    elif directory_key == "other":
        symbol_column = "ACT Symbol"
        default_exchange = ""
    else:
        raise ValueError("directory_name must be 'nasdaq' or 'other'")

    reader = csv.DictReader(io.StringIO(content), delimiter="|")
    fieldnames = set(reader.fieldnames or [])
    required_columns = {symbol_column, "Security Name", "Test Issue"}
    if not required_columns.issubset(fieldnames):
        raise ValueError("The Nasdaq directory is missing required columns.")

    records: list[SymbolCatalogRecord] = []
    for row in reader:
        symbol = normalize_symbol(row.get(symbol_column))
        security_name = str(row.get("Security Name") or "").strip()
        is_test_issue = str(row.get("Test Issue") or "").strip().upper() == "Y"
        if (
            not symbol
            or symbol.startswith("FILE CREATION TIME")
            or not security_name
            or is_test_issue
            or not is_valid_symbol(symbol)
        ):
            continue
        exchange_code = str(row.get("Exchange") or "").strip().upper()
        exchange = EXCHANGE_NAMES.get(exchange_code, exchange_code or default_exchange)
        records.append(
            {
                "symbol": symbol,
                "security_name": security_name,
                "exchange": exchange,
                "is_us_listed": True,
                "is_test_issue": False,
                "verification_source": "nasdaq_trader",
            }
        )
    return records


def download_nasdaq_symbol_catalog(
    timeout_seconds: float = 30.0,
) -> tuple[list[SymbolCatalogRecord], set[str], int]:
    """Download Nasdaq-listed and other US-listed symbol/company records.

    Company names that Nasdaq assigns to more than one symbol are excluded in
    full so the local database can enforce unique symbols and unique names
    without selecting one share class arbitrarily.

    Args:
        timeout_seconds: Maximum network wait for each official directory.

    Returns:
        A tuple containing unique catalog records, the lowercase ambiguous
        company names, and the exact number of records excluded.
    """
    records: list[SymbolCatalogRecord] = []
    sources = (
        (NASDAQ_LISTED_URL, "nasdaq"),
        (OTHER_LISTED_URL, "other"),
    )
    for url, directory_name in sources:
        request = urllib.request.Request(
            url,
            headers={"User-Agent": "StockVision symbol catalog importer"},
        )
        with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
            content = response.read().decode("utf-8-sig")
        records.extend(parse_nasdaq_symbol_directory(content, directory_name))

    name_counts = Counter(
        normalize_search_text(record["security_name"])
        for record in records
    )
    ambiguous_names = {
        company_name
        for company_name, count in name_counts.items()
        if count > 1
    }
    unique_records = [
        record
        for record in records
        if normalize_search_text(record["security_name"]) not in ambiguous_names
    ]
    return unique_records, ambiguous_names, len(records) - len(unique_records)


def replace_symbol_catalog(
    records: list[SymbolCatalogRecord],
) -> int:
    """Replace the local symbol catalog with validated downloaded records.

    Args:
        records: Unique official symbol/company records to persist.

    Returns:
        The number of records stored in the local database.

    Raises:
        SymbolPairValidationError: If a duplicate symbol or case-insensitive
        company name appears in the supplied records.
    """
    symbol_counts = Counter(
        normalize_symbol(record["symbol"])
        for record in records
    )
    if any(count > 1 for count in symbol_counts.values()):
        raise SymbolPairValidationError(
            "duplicate_symbol",
            "The downloaded catalog contains a duplicate stock symbol.",
        )
    name_counts = Counter(
        normalize_search_text(record["security_name"])
        for record in records
    )
    if any(count > 1 for count in name_counts.values()):
        raise SymbolPairValidationError(
            "duplicate_company_name",
            "The downloaded catalog contains a duplicate company name.",
        )

    SymbolCatalog.query.delete(synchronize_session=False)
    db.session.add_all(SymbolCatalog(**record) for record in records)
    db.session.commit()
    return len(records)


def refresh_nasdaq_symbol_catalog(
    timeout_seconds: float = 30.0,
) -> dict[str, int]:
    """Download, validate, and persist the official Nasdaq Trader catalog.

    Args:
        timeout_seconds: Maximum network wait for each official directory.

    Returns:
        Import counts for stored records, ambiguous names, and excluded rows.
    """
    records, ambiguous_names, excluded_records = download_nasdaq_symbol_catalog(
        timeout_seconds
    )
    stored_count = replace_symbol_catalog(records)
    return {
        "stored_records": stored_count,
        "ambiguous_names": len(ambiguous_names),
        "excluded_records": excluded_records,
    }


def is_valid_symbol(value: object | None) -> bool:
    """Return whether a value is a supported stock-symbol format.

    Args:
        value: Raw value to validate after canonical uppercase normalization.

    Returns:
        True when the normalized symbol matches the supported format.
    """
    return bool(SYMBOL_PATTERN.fullmatch(normalize_symbol(value)))


def configured_symbols_from_files(project_root: str | Path) -> list[str]:
    """Return unique canonical symbols configured in project text and CSV files.

    Args:
        project_root: Repository root containing symbol lists and stock data.

    Returns:
        Sorted canonical symbols found in the supported project files.
    """
    project_root = Path(project_root)
    symbols = set()
    for name in ("stocks.txt", "20_more_symbols.txt"):
        path = project_root / name
        if not path.exists():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            symbol = normalize_symbol(line)
            if symbol and not symbol.startswith("#") and is_valid_symbol(symbol):
                symbols.add(symbol)

    stockdata_dir = project_root / "stockdata"
    if stockdata_dir.exists():
        symbols.update(
            path.stem.upper()
            for path in stockdata_dir.glob("*.csv")
            if is_valid_symbol(path.stem)
        )
    return sorted(symbols)


def seed_admin_and_symbols(project_root: str | Path | None = None) -> None:
    """Seed project-configured active symbols into the application database.

    Args:
        project_root: Optional repository root; automatic discovery is used
        when it is omitted.

    Returns:
        None. Missing symbol records are persisted to the configured database.

    Notes:
        Administrator access is deliberately not seeded from an email string.
        Use the authenticated ``grant-admin`` CLI command after the user's
        email ownership has been verified.
    """
    project_root = Path(
        project_root or live_prediction_service.resolve_project_root()
    ).resolve()

    existing_symbols = {
        row.symbol: row
        for row in ManagedSymbol.query.all()
    }
    for symbol in configured_symbols_from_files(project_root):
        if db.session.get(SymbolCatalog, symbol) is None:
            db.session.add(
                SymbolCatalog(
                    symbol=symbol,
                    security_name=symbol,
                    exchange="PROJECT",
                    is_us_listed=True,
                    is_test_issue=False,
                    verification_source="project_config",
                    last_verified_at=utc_now(),
                )
            )
        if symbol not in existing_symbols:
            db.session.add(ManagedSymbol(symbol=symbol, is_active=True))

    db.session.commit()


def get_active_symbols() -> list[str]:
    """Return all active managed stock symbols in canonical sorted order.

    Args:
        None.

    Returns:
        A sorted list of canonical active stock symbols.
    """
    return [
        row.symbol
        for row in (
            ManagedSymbol.query.filter_by(is_active=True)
            .order_by(ManagedSymbol.symbol.asc())
            .all()
        )
    ]


def verify_symbol_has_history(name: str) -> bool:
    """Return whether Yahoo provides recent daily price history for a symbol.

    Args:
        name: Stock symbol to verify with Yahoo Finance.

    Returns:
        True when Yahoo returns at least one recent daily price row.

    Raises:
        SymbolVerificationUnavailable: If Yahoo cannot be reached or yfinance
        is not installed.
    """
    symbol = normalize_symbol(name)
    if yf is None:
        raise SymbolVerificationUnavailable("yfinance is not installed")
    try:
        history = yf.download(
            symbol,
            period="5d",
            interval="1d",
            auto_adjust=False,
            progress=False,
            threads=False,
            timeout=10,
        )
    except Exception as exc:
        raise SymbolVerificationUnavailable(
            f"Yahoo verification failed for {symbol}"
        ) from exc
    return history is not None and not history.empty


def get_eligible_catalog_symbol(name: str) -> SymbolCatalog | None:
    """Return an eligible US catalog record for a normalized symbol.

    Args:
        name: Stock symbol to find using case-insensitive normalization.

    Returns:
        The eligible non-test US catalog record, or None when unavailable.
    """
    symbol = normalize_symbol(name)
    record = db.session.get(SymbolCatalog, symbol)
    if (
        record is None
        or not record.is_us_listed
        or record.is_test_issue
        or record.verification_source not in {"nasdaq_trader", "yfinance"}
    ):
        return None
    return record


def mark_catalog_symbol_verified(record: SymbolCatalog) -> None:
    """Record a successful Yahoo verification for a catalog symbol.

    Args:
        record: Catalog record successfully checked against Yahoo Finance.

    Returns:
        None. The in-memory record is updated for the next database commit.
    """
    record.verification_source = "yfinance"
    record.last_verified_at = utc_now()


def activate_symbol(
    symbol_value: object,
    company_name_value: object,
    user_id: int | None = None,
) -> ManagedSymbol:
    """Validate and activate one canonical symbol/company pair.

    Args:
        symbol_value: Stock symbol to validate and activate.
        company_name_value: Company name that must match the catalog symbol.
        user_id: Optional administrator ID responsible for the activation.

    Returns:
        The newly created or updated managed-symbol record.

    Raises:
        SymbolPairValidationError: If the supplied pair is incomplete, has an
        unsupported type, or does not exactly match the official catalog.
    """
    catalog_record = validate_symbol_company_pair(
        symbol_value,
        company_name_value,
    )
    symbol = catalog_record.symbol
    managed = db.session.get(ManagedSymbol, symbol)
    if managed is None:
        managed = ManagedSymbol(
            symbol=symbol,
            is_active=True,
            added_by_user_id=user_id,
        )
        db.session.add(managed)
    else:
        managed.is_active = True
        if user_id is not None:
            managed.added_by_user_id = user_id

    SymbolRequest.query.filter_by(symbol=symbol).delete(synchronize_session=False)
    db.session.commit()
    return managed


def deactivate_symbol(symbol: object) -> bool:
    """Deactivate an active managed stock symbol.

    Args:
        symbol: Stock symbol to normalize and deactivate.

    Returns:
        True when an active record was changed, otherwise False.
    """
    symbol = normalize_symbol(symbol)
    managed = db.session.get(ManagedSymbol, symbol)
    if managed is None or not managed.is_active:
        return False
    removed_at = utc_now()
    try:
        managed.is_active = False
        notification_service.queue_stock_removed_events_and_delete_rules(
            symbol,
            operation_key=f"deactivate:{symbol}:{removed_at.isoformat()}",
            removed_at=removed_at,
            commit=False,
        )
        Watchlist.query.filter_by(stock_symbol=symbol).delete(
            synchronize_session=False
        )
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    return True
