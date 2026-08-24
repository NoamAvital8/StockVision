from __future__ import annotations

import multiprocessing
import sqlite3
import traceback
from pathlib import Path

import pytest
from filelock import Timeout

from website.services.database_service import (
    DatabaseInitializationError,
    initialize_runtime_database,
    runtime_database_lock,
    validate_sqlite_database,
)


def create_app_in_process(
    instance_path: str,
    result_queue: multiprocessing.Queue,
) -> None:
    """Create one application process against a shared runtime directory.

    Args:
        instance_path: Absolute Flask instance directory shared by all workers.
        result_queue: Multiprocessing queue receiving success counts or an error.

    Returns:
        None. A serializable result is placed on the supplied queue.
    """
    try:
        from website import create_app

        application = create_app(
            {
                "TESTING": True,
                "INSTANCE_PATH": instance_path,
                "LIVE_PREDICTIONS_ENABLED": False,
                "WTF_CSRF_ENABLED": False,
                "RATELIMIT_ENABLED": False,
            }
        )
        database_path = Path(application.instance_path) / "stockvision.db"
        connection = sqlite3.connect(database_path)
        try:
            counts = (
                connection.execute(
                    "SELECT COUNT(*) FROM symbol_catalog"
                ).fetchone()[0],
                connection.execute(
                    "SELECT COUNT(*) FROM managed_symbol"
                ).fetchone()[0],
            )
        finally:
            connection.close()
        result_queue.put(("ok", counts))
    except Exception:
        result_queue.put(("error", traceback.format_exc()))


def create_valid_database(path: Path, *, include_user: bool = False) -> None:
    """Create a minimal SQLite database satisfying runtime seed invariants.

    Args:
        path: Database file created for the current test.
        include_user: Whether to add one private user row.

    Returns:
        None. A valid public catalog and required tables are written to disk.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    connection.executescript(
        """
        CREATE TABLE user (id INTEGER PRIMARY KEY, username TEXT);
        CREATE TABLE watchlist (id INTEGER PRIMARY KEY);
        CREATE TABLE stock_notification (id INTEGER PRIMARY KEY);
        CREATE TABLE symbol_request (id INTEGER PRIMARY KEY);
        CREATE TABLE bug_report (id INTEGER PRIMARY KEY);
        CREATE TABLE admin_user (id INTEGER PRIMARY KEY);
        CREATE TABLE symbol_catalog (symbol TEXT PRIMARY KEY);
        CREATE TABLE managed_symbol (symbol TEXT PRIMARY KEY);
        """
    )
    connection.executemany(
        "INSERT INTO symbol_catalog(symbol) VALUES (?)",
        ((f"S{index:05d}",) for index in range(12_000)),
    )
    connection.executemany(
        "INSERT INTO managed_symbol(symbol) VALUES (?)",
        ((f"M{index:03d}",) for index in range(220)),
    )
    if include_user:
        connection.execute(
            "INSERT INTO user(id, username) VALUES (1, 'private-user')"
        )
    connection.commit()
    connection.close()


def test_missing_runtime_database_is_initialized_from_seed(tmp_path: Path) -> None:
    """A fresh runtime location receives an exact atomic copy of the seed.

    Args:
        tmp_path: Isolated temporary directory supplied by pytest.

    Returns:
        None.
    """
    seed = tmp_path / "seed" / "stockvision_seed.db"
    runtime = tmp_path / "instance" / "stockvision.db"
    create_valid_database(seed)

    copied = initialize_runtime_database(runtime, seed)

    assert copied is True
    assert runtime.read_bytes() == seed.read_bytes()
    assert list(runtime.parent.glob(".stockvision-seed-*.db.tmp")) == []


def test_existing_runtime_database_is_never_overwritten(tmp_path: Path) -> None:
    """Initialization preserves a valid existing database containing user data.

    Args:
        tmp_path: Isolated temporary directory supplied by pytest.

    Returns:
        None.
    """
    seed = tmp_path / "stockvision_seed.db"
    runtime = tmp_path / "stockvision.db"
    create_valid_database(seed)
    create_valid_database(runtime, include_user=True)

    copied = initialize_runtime_database(runtime, seed)

    assert copied is False
    connection = sqlite3.connect(runtime)
    try:
        assert connection.execute("SELECT COUNT(*) FROM user").fetchone()[0] == 1
    finally:
        connection.close()


def test_missing_seed_is_a_controlled_startup_error(tmp_path: Path) -> None:
    """Reject startup when no validated distributable seed is available.

    Args:
        tmp_path: Isolated temporary directory supplied by pytest.

    Returns:
        None. A defined error is raised and no runtime database appears.
    """
    runtime = tmp_path / "instance" / "stockvision.db"

    with pytest.raises(DatabaseInitializationError):
        initialize_runtime_database(runtime, tmp_path / "missing.db")

    assert runtime.exists() is False


def test_empty_existing_runtime_database_is_rejected_not_overwritten(
    tmp_path: Path,
) -> None:
    """Fail safely instead of replacing an existing corrupt runtime file.

    Args:
        tmp_path: Isolated temporary directory supplied by pytest.

    Returns:
        None. The zero-byte file remains available for manual recovery.
    """
    seed = tmp_path / "stockvision_seed.db"
    runtime = tmp_path / "stockvision.db"
    create_valid_database(seed)
    runtime.touch()

    with pytest.raises(DatabaseInitializationError):
        initialize_runtime_database(runtime, seed)

    assert runtime.exists()
    assert runtime.stat().st_size == 0


def test_private_rows_make_a_seed_invalid(tmp_path: Path) -> None:
    """Prevent a database containing a user from becoming an image seed.

    Args:
        tmp_path: Isolated temporary directory supplied by pytest.

    Returns:
        None. A defined privacy validation error is raised.
    """
    seed = tmp_path / "stockvision_seed.db"
    create_valid_database(seed, include_user=True)

    with pytest.raises(DatabaseInitializationError):
        initialize_runtime_database(tmp_path / "runtime.db", seed)


@pytest.mark.parametrize(
    "table_name",
    [
        "account_token",
        "account_email_throttle",
        "forum_post_dislike",
        "forum_comment_dislike",
        "forum_discussion_creation",
        "forum_comment_creation",
    ],
)
def test_private_rows_make_a_future_seed_invalid(
    tmp_path: Path,
    table_name: str,
) -> None:
    """Reject private account or forum data when a future seed has the table.

    Args:
        tmp_path: Isolated temporary directory supplied by pytest.
        table_name: New private table populated for the privacy check.

    Returns:
        None. A defined privacy error identifies the populated private table.
    """
    seed = tmp_path / f"{table_name}.db"
    create_valid_database(seed)
    connection = sqlite3.connect(seed)
    connection.execute(f'CREATE TABLE "{table_name}" (id INTEGER PRIMARY KEY)')
    connection.execute(f'INSERT INTO "{table_name}"(id) VALUES (1)')
    connection.commit()
    connection.close()

    with pytest.raises(DatabaseInitializationError, match=table_name):
        initialize_runtime_database(tmp_path / "runtime.db", seed)


def test_foreign_key_corruption_is_rejected(tmp_path: Path) -> None:
    """Reject a database containing an orphaned foreign-key reference.

    Args:
        tmp_path: Isolated temporary directory supplied by pytest.

    Returns:
        None. SQLite foreign-key validation raises the defined startup error.
    """
    database_path = tmp_path / "orphan.db"
    create_valid_database(database_path)
    connection = sqlite3.connect(database_path)
    connection.execute(
        "CREATE TABLE orphan_child ("
        "id INTEGER PRIMARY KEY, "
        "user_id INTEGER REFERENCES user(id))"
    )
    connection.execute("INSERT INTO orphan_child(id, user_id) VALUES (1, 999)")
    connection.commit()
    connection.close()

    with pytest.raises(DatabaseInitializationError, match="foreign-key"):
        validate_sqlite_database(
            database_path,
            require_private_tables_empty=False,
        )


def test_runtime_database_lock_rejects_a_competing_initializer(
    tmp_path: Path,
) -> None:
    """Serialize startup work that targets one shared SQLite database.

    Args:
        tmp_path: Isolated temporary directory supplied by pytest.

    Returns:
        None. A second independent lock cannot enter while the first is held.
    """
    runtime = tmp_path / "instance" / "stockvision.db"
    runtime.parent.mkdir(parents=True)

    with runtime_database_lock(runtime, timeout_seconds=0):
        with pytest.raises(Timeout):
            with runtime_database_lock(runtime, timeout_seconds=0):
                pytest.fail("A competing database initializer acquired the lock.")


def test_four_application_processes_share_one_safe_startup(
    tmp_path: Path,
) -> None:
    """Start four app factories without racing schema migration or seed writes.

    Args:
        tmp_path: Isolated shared instance directory supplied by pytest.

    Returns:
        None. Every process starts and sees the complete public seed database.
    """
    context = multiprocessing.get_context("spawn")
    result_queue = context.Queue()
    instance_path = str((tmp_path / "shared-instance").resolve())
    processes = [
        context.Process(
            target=create_app_in_process,
            args=(instance_path, result_queue),
        )
        for _ in range(4)
    ]

    for process in processes:
        process.start()
    for process in processes:
        process.join(timeout=60)
    stuck_processes = [process for process in processes if process.is_alive()]
    if stuck_processes:
        for process in stuck_processes:
            process.terminate()
            process.join(timeout=5)
        pytest.fail("One or more concurrent application startups timed out.")

    results = [result_queue.get(timeout=5) for _ in processes]
    assert [process.exitcode for process in processes] == [0, 0, 0, 0]
    assert all(result[0] == "ok" for result in results), results
    assert all(result[1][0] >= 12_000 for result in results)
    assert all(result[1][1] == 220 for result in results)
