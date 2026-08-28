"""Create safe, non-login demonstration forum and support content.

The distributable SQLite catalog intentionally contains no user/forum rows.
Cold-start content is therefore created in the runtime database only, with
reserved ``.invalid`` email addresses and deliberately unusable password
hashes. These public demonstration profiles are unverified, cannot sign in,
and do not appear in verified-user private-chat discovery.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from .. import db
from ..forum_models import (
    ForumComment,
    ForumCommentLike,
    ForumPost,
    ForumPostDislike,
    ForumPostLike,
)
from ..models import BugReport, User, utc_now


DEMO_PROFILE_PREFIX = "StockVisionDemo"
DISABLED_PASSWORD_HASH = "!stockvision-demonstration-account-disabled!"
DEMO_BUG_REPORTS = (
    (
        0,
        "stockvision-demo-missing-symbol-search",
        "I could not find the stock I was looking for in the stock search. "
        "Please check whether its symbol can be added.",
        "/stocks",
        timedelta(hours=16),
    ),
    (
        1,
        "stockvision-demo-missing-watchlist-stock",
        "The stock I searched for does not appear on the site, so I cannot "
        "add it to my watchlist.",
        "/stocks",
        timedelta(hours=8),
    ),
)


class ForumSeedError(RuntimeError):
    """Raised when empty-forum demonstration content cannot be persisted."""


def seed_forum_if_empty() -> bool:
    """Seed deterministic public discussions and two support reports once.

    Existing posts always win: the function never overwrites or supplements a
    community that already has content. A reserved demo-profile username is
    also a permanent marker, preventing deleted sample posts from reappearing
    on a later restart.

    Existing demonstration profiles from the earlier forum-only seed receive
    the two support reports as an idempotent backfill. The return value still
    describes whether the forum itself was created in this call.

    :return: ``True`` when three profiles and sample discussions were created;
        ``False`` when forum content or the permanent marker already existed.
    :raises ForumSeedError: If the database rejects the atomic seed transaction.
    """
    existing_profiles = _demo_profiles()
    if ForumPost.query.first() is not None or existing_profiles:
        if existing_profiles:
            _backfill_demo_bug_reports(existing_profiles)
        return False

    moment = utc_now()
    profiles = [
        User(
            username=f"{DEMO_PROFILE_PREFIX}{index}",
            email=f"stockvision-demo-{index}@example.invalid",
            password_hash=DISABLED_PASSWORD_HASH,
            email_verified_at=None,
            created_at=moment - timedelta(days=10 - index),
        )
        for index in range(1, 4)
    ]
    try:
        db.session.add_all(profiles)
        db.session.flush()
        posts = [
            ForumPost(
                author_id=profiles[0].id,
                subject="איך אתם משלבים Signal Score עם ניהול סיכונים?",
                body=(
                    "פתחתי דיון לדוגמה על שילוב תוצאת המודלים עם גודל פוזיציה, "
                    "Stop Loss ופיזור. המידע באתר הוא מחקרי ולא ייעוץ השקעות."
                ),
                created_at=moment - timedelta(days=3),
            ),
            ForumPost(
                author_id=profiles[1].id,
                subject="מעקב אחרי מניות בתקופות תנודתיות",
                body=(
                    "באילו מדדים טכניים אתם נעזרים לצד התחזית? אפשר להשוות כאן "
                    "RSI, MACD, ממוצעים נעים ורמות פיבונאצ׳י."
                ),
                created_at=moment - timedelta(days=2),
            ),
            ForumPost(
                author_id=profiles[2].id,
                subject="שאלות על התראות מחיר ו-BUY",
                body=(
                    "זהו דיון קבלת פנים לדוגמה. אפשר לשאול על התראות מחיר, "
                    "Watchlist, תחזיות וצ׳אט פרטי."
                ),
                created_at=moment - timedelta(days=1),
            ),
        ]
        db.session.add_all(posts)
        db.session.flush()
        comments = [
            ForumComment(
                post_id=posts[0].id,
                author_id=profiles[1].id,
                body="אני מתחיל/ה מהפסד מרבי לעסקה ורק אז בוחן/ת את עוצמת האות.",
                created_at=moment - timedelta(days=2, hours=20),
            ),
            ForumComment(
                post_id=posts[1].id,
                author_id=profiles[2].id,
                body="בתנודתיות גבוהה אני בודק/ת גם VIX ונפח מסחר לפני החלטה.",
                created_at=moment - timedelta(days=1, hours=18),
            ),
            ForumComment(
                post_id=posts[2].id,
                author_id=profiles[0].id,
                body="אפשר להגדיר עד עשר התראות מחיר פעילות ולבחור דוא״ל או Web Push.",
                created_at=moment - timedelta(hours=18),
            ),
        ]
        db.session.add_all(comments)
        db.session.flush()
        _add_missing_demo_bug_reports(profiles, moment)
        db.session.add_all(
            [
                ForumPostLike(user_id=profiles[1].id, post_id=posts[0].id),
                ForumPostLike(user_id=profiles[2].id, post_id=posts[0].id),
                ForumPostDislike(user_id=profiles[0].id, post_id=posts[1].id),
                ForumCommentLike(
                    user_id=profiles[0].id,
                    comment_id=comments[0].id,
                ),
            ]
        )
        db.session.commit()
    except IntegrityError:
        # Another replica may have won the same first-start race.
        db.session.rollback()
        if User.query.filter(
            User.username.like(f"{DEMO_PROFILE_PREFIX}%")
        ).first():
            return False
        raise ForumSeedError("The forum demonstration seed conflicted.") from None
    except SQLAlchemyError as exc:
        db.session.rollback()
        raise ForumSeedError(
            "The forum demonstration content could not be stored."
        ) from exc
    return True


def _demo_profiles() -> list[User]:
    """Return reserved disabled profiles in deterministic username order."""
    return (
        User.query.filter(User.username.like(f"{DEMO_PROFILE_PREFIX}%"))
        .order_by(User.username.asc())
        .all()
    )


def _add_missing_demo_bug_reports(
    profiles: list[User],
    moment: datetime,
) -> int:
    """Stage any missing deterministic demo reports without sending email."""
    if len(profiles) < 2:
        return 0
    keys = tuple(definition[1] for definition in DEMO_BUG_REPORTS)
    existing_keys = {
        key
        for (key,) in db.session.query(BugReport.idempotency_key)
        .filter(BugReport.idempotency_key.in_(keys))
        .all()
    }
    added = 0
    for profile_index, key, description, page_url, age in DEMO_BUG_REPORTS:
        if key in existing_keys:
            continue
        db.session.add(
            BugReport(
                user_id=profiles[profile_index].id,
                idempotency_key=key,
                description=description,
                page_url=page_url,
                user_agent="StockVision cold seed",
                delivery_status="demo_seeded",
                fixed=None,
                created_at=moment - age,
            )
        )
        added += 1
    return added


def _backfill_demo_bug_reports(profiles: list[User]) -> None:
    """Add support examples to databases created by the forum-only seed."""
    try:
        if _add_missing_demo_bug_reports(profiles, utc_now()) == 0:
            return
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        keys = tuple(definition[1] for definition in DEMO_BUG_REPORTS)
        if (
            BugReport.query.filter(BugReport.idempotency_key.in_(keys)).count()
            == len(keys)
        ):
            return
        raise ForumSeedError(
            "The demonstration support-report backfill conflicted."
        ) from None
    except SQLAlchemyError as exc:
        db.session.rollback()
        raise ForumSeedError(
            "The demonstration support reports could not be stored."
        ) from exc
