"""Integration coverage for the authenticated forum personal area."""

from __future__ import annotations

import pytest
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
from website.services.account_service import delete_user_account

from .helpers import DEFAULT_PASSWORD, create_user, login_as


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
    assert (
        f'href="/forum/personal-area/posts/{owner_post_id}/likes"'
        in posts_html
    )
    assert (
        f'href="/forum/personal-area/posts/{owner_post_id}/dislikes"'
        in posts_html
    )
    assert 'aria-selected="true"' in posts_html

    forum_index_html = client.get("/forum/").get_data(as_text=True)
    assert (
        f'href="/forum/personal-area/posts/{owner_post_id}/likes"'
        in forum_index_html
    )
    assert (
        f'href="/forum/personal-area/posts/{owner_post_id}/dislikes"'
        in forum_index_html
    )

    owned_post_html = client.get(
        f"/forum/posts/{owner_post_id}"
    ).get_data(as_text=True)
    assert (
        f'href="/forum/personal-area/posts/{owner_post_id}/likes"'
        in owned_post_html
    )
    assert (
        f'href="/forum/personal-area/posts/{owner_post_id}/dislikes"'
        in owned_post_html
    )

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
    assert (
        f'href="/forum/personal-area/comments/{owner_comment_id}/likes"'
        in comments_html
    )
    owned_comment_thread_html = client.get(
        f"/forum/posts/{other_post_id}"
    ).get_data(as_text=True)
    assert (
        f'href="/forum/personal-area/comments/{owner_comment_id}/likes"'
        in owned_comment_thread_html
    )
    assert (
        f'href="/forum/personal-area/comments/{owner_comment_id}/dislikes"'
        in owned_comment_thread_html
    )
    assert (
        f'href="/forum/personal-area/comments/{owner_comment_id}/dislikes"'
        in comments_html
    )


def test_personal_area_rejects_unknown_tab(
    app: Flask,
    client: FlaskClient,
) -> None:
    """Return a controlled bad request for unsupported activity tabs."""
    create_user(app, "PersonalTabUser")
    login_as(client, "PersonalTabUser")

    response = client.get("/forum/personal-area?tab=unknown")

    assert response.status_code == 400


@pytest.mark.parametrize(
    ("content_type", "reaction_type"),
    [
        ("posts", "likes"),
        ("posts", "dislikes"),
        ("comments", "likes"),
        ("comments", "dislikes"),
    ],
)
def test_personal_reaction_details_track_add_remove_and_deleted_user(
    app: Flask,
    client: FlaskClient,
    content_type: str,
    reaction_type: str,
) -> None:
    """List live reactors, remove untoggled rows, and anonymize deletions."""
    owner = create_user(app, f"Owner{content_type}{reaction_type}")
    reactor_name = f"Reactor{content_type}{reaction_type}"
    reactor = create_user(app, reactor_name)

    with app.app_context():
        post = ForumPost(
            author_id=owner.id,
            subject=f"Reaction target {content_type} {reaction_type}",
            body="Owned reaction target body",
        )
        db.session.add(post)
        db.session.flush()
        comment = ForumComment(
            post_id=post.id,
            author_id=owner.id,
            body="Owned comment reaction target",
        )
        db.session.add(comment)
        db.session.commit()
        item_id = post.id if content_type == "posts" else comment.id

    detail_url = (
        f"/forum/personal-area/{content_type}/{item_id}/{reaction_type}"
    )
    toggle_url = (
        f"/forum/{content_type}/{item_id}/"
        f"{'like' if reaction_type == 'likes' else 'dislike'}"
    )
    reactor_client = app.test_client()
    assert login_as(reactor_client, reactor_name).status_code == 302
    assert reactor_client.post(toggle_url).status_code == 302

    assert login_as(client, owner.username).status_code == 302
    added_response = client.get(detail_url)
    added_html = added_response.get_data(as_text=True)
    assert added_response.status_code == 200
    assert reactor_name in added_html
    assert "משתמש שנמחק" not in added_html

    assert reactor_client.post(toggle_url).status_code == 302
    removed_html = client.get(detail_url).get_data(as_text=True)
    assert reactor_name not in removed_html
    assert "הרשימה מתעדכנת מיד" in removed_html

    assert reactor_client.post(toggle_url).status_code == 302
    with app.app_context():
        delete_user_account(reactor.id, DEFAULT_PASSWORD, reactor_name)

    deleted_response = client.get(detail_url)
    deleted_html = deleted_response.get_data(as_text=True)
    assert deleted_response.status_code == 200
    assert reactor_name not in deleted_html
    assert "משתמש שנמחק" in deleted_html


def test_personal_reaction_details_are_owner_only_and_validate_path(
    app: Flask,
    client: FlaskClient,
) -> None:
    """Hide another author's reaction lists and reject invalid path values."""
    owner = create_user(app, "ReactionListOwner")
    outsider = create_user(app, "ReactionListOutsider")
    with app.app_context():
        post = ForumPost(
            author_id=owner.id,
            subject="Private reaction list target",
            body="Only the content owner may inspect names.",
        )
        db.session.add(post)
        db.session.commit()
        post_id = post.id

    anonymous = client.get(
        f"/forum/personal-area/posts/{post_id}/likes"
    )
    assert anonymous.status_code == 302
    assert "/login" in anonymous.headers["Location"]

    assert login_as(client, outsider.username).status_code == 302
    outsider_html = client.get(f"/forum/posts/{post_id}").get_data(as_text=True)
    assert f"/forum/personal-area/posts/{post_id}/likes" not in outsider_html
    assert f"/forum/personal-area/posts/{post_id}/dislikes" not in outsider_html
    outsider_index_html = client.get("/forum/").get_data(as_text=True)
    assert f"/forum/personal-area/posts/{post_id}/likes" not in outsider_index_html
    assert (
        f"/forum/personal-area/posts/{post_id}/dislikes"
        not in outsider_index_html
    )
    assert (
        client.get(f"/forum/personal-area/posts/{post_id}/likes").status_code
        == 404
    )
    assert (
        client.get(f"/forum/personal-area/videos/{post_id}/likes").status_code
        == 404
    )
    assert (
        client.get(f"/forum/personal-area/posts/{post_id}/hearts").status_code
        == 404
    )
