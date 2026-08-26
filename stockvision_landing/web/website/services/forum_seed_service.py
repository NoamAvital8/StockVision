"""Create safe, non-login demonstration content for an empty forum.

The distributable SQLite catalog intentionally contains no user/forum rows.
Cold-start content is therefore created in the runtime database only, with
reserved ``.invalid`` email addresses and deliberately unusable password
hashes.  These public demonstration profiles are unverified, cannot sign in,
and do not appear in verified-user private-chat discovery.
"""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from .. import db
from ..forum_models import (
    ForumComment,
    ForumCommentLike,
    ForumPost,
    ForumPostDislike,
    ForumPostLike,
)
from ..models import User, utc_now


DEMO_PROFILE_PREFIX = "StockVisionDemo"
DISABLED_PASSWORD_HASH = "!stockvision-demonstration-account-disabled!"


class ForumSeedError(RuntimeError):
    """Raised when empty-forum demonstration content cannot be persisted."""


def seed_forum_if_empty() -> bool:
    """Seed deterministic public discussions once when the forum is empty.

    Existing posts always win: the function never overwrites or supplements a
    community that already has content.  A reserved demo-profile username is
    also a permanent marker, preventing deleted sample posts from reappearing
    on a later restart.

    :return: ``True`` when three profiles and sample discussions were created;
        ``False`` when content or the permanent marker already existed.
    :raises ForumSeedError: If the database rejects the atomic seed transaction.
    """
    if ForumPost.query.first() is not None:
        return False
    if User.query.filter(User.username.like(f"{DEMO_PROFILE_PREFIX}%")).first():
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
