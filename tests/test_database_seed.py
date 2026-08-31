from __future__ import annotations

import sqlite3
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SEED_DATABASE = (
    PROJECT_ROOT
    / "stockvision_landing"
    / "web"
    / "seed"
    / "stockvision_seed.db"
)


def test_distributable_database_contains_only_public_seed_data() -> None:
    """Keep the image seed useful while preventing private-data publication.

    Args:
        None.

    Returns:
        None. Assertions verify integrity, catalog coverage, and empty user tables.
    """
    assert SEED_DATABASE.is_file()
    connection = sqlite3.connect(f"file:{SEED_DATABASE}?mode=ro", uri=True)
    try:
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert connection.execute("PRAGMA foreign_key_check").fetchone() is None
        assert connection.execute(
            "SELECT COUNT(*) FROM symbol_catalog"
        ).fetchone()[0] >= 12_000
        assert connection.execute(
            "SELECT COUNT(*) FROM managed_symbol"
        ).fetchone()[0] == 220
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        private_tables = {
            "user",
            "watchlist",
            "buy_signal_subscription",
            "stock_notification",
            "symbol_request",
            "bug_report",
            "admin_user",
            "account_token",
            "account_email_throttle",
            "push_subscription",
            "notification_event",
            "notification_delivery",
            "stock_signal_state",
            "forum_post",
            "forum_comment",
            "forum_post_like",
            "forum_comment_like",
            "forum_post_dislike",
            "forum_comment_dislike",
            "forum_discussion_creation",
            "forum_comment_creation",
        }
        for table_name in sorted(private_tables & tables):
            assert connection.execute(
                f'SELECT COUNT(*) FROM "{table_name}"'
            ).fetchone()[0] == 0
    finally:
        connection.close()
