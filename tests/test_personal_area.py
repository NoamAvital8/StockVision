"""Integration coverage for the authenticated forum personal area."""

from __future__ import annotations

from flask import Flask
from flask.testing import FlaskClient

from website import db
from website.forum_models import (
    ForumComment,
    ForumCommentDislike,
    ForumCommentLike,
    ForumPost,
    ForumPostDislike,
    ForumPostLike,
)

from .helpers import create_user, login_as


def test_personal_area_requires_authentication(client: FlaskClient) -> None:
    """Redirect anonymous visitors to sign in before showing private activity."""
    response = client.get("/forum/personal-area")

    assert response.status_code == 302
    assert "/login" in response.headers["Location"]


def test_personal_area_summarizes_received_reactions_and_filters_content(
    app: Flask,
    client: FlaskClient,
) -> None:
    """Count reactions on owned content and link both activity tabs correctly."""
    owner = create_user(app, "PersonalOwner")
    other = create_user(app, "PersonalOther")
    reactor = create_user(app, "PersonalReactor")

    with app.app_context():
        owner_post = ForumPost(
            author_id=owner.id,
            subject="Owner market outlook",
            body="Owner post body",
        )
        other_post = ForumPost(
            author_id=other.id,
            subject="Other market outlook",
            body="Other post body",
        )
        db.session.add_all([owner_post, other_post])
        db.session.flush()

        owner_comment = ForumComment(
            post_id=other_post.id,
            author_id=owner.id,
            body="Owner comment body",
        )
        other_comment = ForumComment(
            post_id=owner_post.id,
            author_id=other.id,
            body="Other comment body",
        )
        db.session.add_all([owner_comment, other_comment])
        db.session.flush()

        db.session.add_all(
            [
                ForumPostLike(user_id=other.id, post_id=owner_post.id),
                ForumPostLike(user_id=reactor.id, post_id=owner_post.id),
                ForumPostDislike(user_id=reactor.id, post_id=owner_post.id),
                ForumCommentLike(user_id=other.id, comment_id=owner_comment.id),
                ForumCommentDislike(
                    user_id=reactor.id,
                    comment_id=owner_comment.id,
                ),
                # This reaction belongs to somebody else's content and must
                # not be included in the owner's received-reaction totals.
                ForumCommentLike(user_id=owner.id, comment_id=other_comment.id),
            ]
        )
        db.session.commit()
        owner_post_id = owner_post.id
        other_post_id = other_post.id
        owner_comment_id = owner_comment.id

    assert login_as(client, "PersonalOwner").status_code == 302

    posts_response = client.get("/forum/personal-area")
    posts_html = posts_response.get_data(as_text=True)
    assert posts_response.status_code == 200
    assert "אזור אישי" in posts_html
    assert "לייקים שקיבלת" in posts_html
    assert ">3<" in posts_html
    assert "דיסלייקים שקיבלת" in posts_html
    assert ">2<" in posts_html
    assert "Owner market outlook" in posts_html
    assert "Other market outlook" not in posts_html
    assert "PersonalReactor" not in posts_html
    assert f'href="/forum/posts/{owner_post_id}"' in posts_html
    assert 'aria-selected="true"' in posts_html

    comments_response = client.get("/forum/personal-area?tab=comments")
    comments_html = comments_response.get_data(as_text=True)
    assert comments_response.status_code == 200
    assert "Owner comment body" in comments_html
    assert "Other comment body" not in comments_html
    assert "PersonalReactor" not in comments_html
    assert (
        f'href="/forum/posts/{other_post_id}#comment-{owner_comment_id}"'
        in comments_html
    )
    assert "מעבר לתגובה" in comments_html


def test_personal_area_rejects_unknown_tab(
    app: Flask,
    client: FlaskClient,
) -> None:
    """Return a controlled bad request for unsupported activity tabs."""
    create_user(app, "PersonalTabUser")
    login_as(client, "PersonalTabUser")

    response = client.get("/forum/personal-area?tab=unknown")

    assert response.status_code == 400
