import re
from pathlib import Path

from sqlalchemy import func, or_, text

from . import live_prediction_service
from .. import db
from ..models import (
    AdminUser,
    ManagedSymbol,
    PRIMARY_ADMIN_EMAIL,
    SymbolCatalog,
    SymbolRequest,
    utc_now,
)

try:
    import yfinance as yf
except ImportError:  # pragma: no cover - dependency failure is handled at runtime
    yf = None


SYMBOL_PATTERN = re.compile(r"^[A-Z0-9][A-Z0-9.-]{0,15}$")


class SymbolVerificationUnavailable(RuntimeError):
    """Raised when the external market-data provider cannot verify a symbol."""


def ensure_symbol_catalog_indexes() -> None:
    """Create missing symbol-catalog indexes for new and existing databases.

    Returns:
        None. The configured database schema is updated in place when needed.
    """
    db.session.execute(
        text(
            "CREATE UNIQUE INDEX IF NOT EXISTS "
            "uq_symbol_catalog_security_name_lower "
            "ON symbol_catalog (lower(security_name))"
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


def is_valid_symbol(value):
    return bool(SYMBOL_PATTERN.fullmatch(normalize_symbol(value)))


def configured_symbols_from_files(project_root):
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


def seed_admin_and_symbols(project_root=None):
    project_root = Path(
        project_root or live_prediction_service.resolve_project_root()
    ).resolve()

    if AdminUser.query.filter_by(email=PRIMARY_ADMIN_EMAIL).first() is None:
        db.session.add(AdminUser(email=PRIMARY_ADMIN_EMAIL))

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


def get_active_symbols():
    return [
        row.symbol
        for row in (
            ManagedSymbol.query.filter_by(is_active=True)
            .order_by(ManagedSymbol.symbol.asc())
            .all()
        )
    ]


def verify_symbol_has_history(name: str) -> bool:
    """Return whether Yahoo provides recent daily price history for a symbol."""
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
    """Return an eligible US catalog record for a normalized symbol."""
    symbol = normalize_symbol(name)
    record = db.session.get(SymbolCatalog, symbol)
    if record is None or not record.is_us_listed or record.is_test_issue:
        return None
    return record


def mark_catalog_symbol_verified(record: SymbolCatalog) -> None:
    """Record a successful Yahoo verification for a catalog symbol."""
    record.verification_source = "yfinance"
    record.last_verified_at = utc_now()


def activate_symbol(symbol, user_id=None):
    symbol = normalize_symbol(symbol)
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


def deactivate_symbol(symbol):
    symbol = normalize_symbol(symbol)
    managed = db.session.get(ManagedSymbol, symbol)
    if managed is None or not managed.is_active:
        return False
    managed.is_active = False
    db.session.commit()
    return True
