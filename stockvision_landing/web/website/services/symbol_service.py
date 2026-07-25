import re
from pathlib import Path

from . import live_prediction_service
from .. import db
from ..models import AdminUser, ManagedSymbol, PRIMARY_ADMIN_EMAIL, SymbolRequest


SYMBOL_PATTERN = re.compile(r"^[A-Z0-9][A-Z0-9.-]{0,15}$")


def normalize_symbol(value):
    return str(value or "").strip().upper()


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
