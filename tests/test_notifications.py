def test_staff_can_retrieve_empty_notification_inbox(
    client,
    staff_token,
):
    response = client.get(
        "/notifications",
        headers={
            "Authorization": f"Bearer {staff_token}"
        },
    )

    assert response.status_code == 200

    data = response.get_json()

    assert data["items"] == []
    assert data["pagination"]["total_items"] == 0


def test_staff_can_retrieve_unread_notification_count(
    client,
    staff_token,
):
    response = client.get(
        "/notifications/unread-count",
        headers={
            "Authorization": f"Bearer {staff_token}"
        },
    )

    assert response.status_code == 200
    assert response.get_json()["unread_count"] == 0


def test_notifications_require_authentication(client):

    response = client.get("/notifications")

    assert response.status_code == 401


import pytest

from app.extensions.extensions import db
from app.models.models import Notification


@pytest.fixture()
def case_notification(
    app,
    new_case,
    admin_user,
    staff_user,
):

    notification = Notification(
        recipient_id=staff_user.user_id,
        actor_id=admin_user.user_id,
        case_id=new_case.case_id,
        event_type="case_assigned",
    )

    db.session.add(notification)
    db.session.commit()

    return notification


def test_staff_can_retrieve_owned_notification(
    client,
    staff_token,
    case_notification,
):

    response = client.get(
        "/notifications",
        headers={
            "Authorization": f"Bearer {staff_token}"
        },
    )

    assert response.status_code == 200

    data = response.get_json()

    assert data["pagination"]["total_items"] == 1

    notification = data["items"][0]

    assert notification["notification_id"] == (
        case_notification.notification_id
    )

    assert notification["event_type"] == "case_assigned"
    assert notification["task_id"] is None
    assert notification["read_at"] is None
    assert notification["is_read"] is False


def test_unread_count_includes_owned_notification(
    client,
    staff_token,
    case_notification,
):

    response = client.get(
        "/notifications/unread-count",
        headers={
            "Authorization": f"Bearer {staff_token}"
        },
    )

    assert response.status_code == 200
    assert response.get_json()["unread_count"] == 1


def test_admin_cannot_see_staff_notifications(
    client,
    admin_token,
    case_notification,
):

    headers = {
        "Authorization": f"Bearer {admin_token}"
    }

    response = client.get(
        "/notifications",
        headers=headers,
    )

    assert response.status_code == 200
    assert response.get_json()["items"] == []

    response = client.get(
        "/notifications/unread-count",
        headers=headers,
    )

    assert response.status_code == 200
    assert response.get_json()["unread_count"] == 0


def test_admin_cannot_mark_staff_notification_read(
    client,
    admin_token,
    case_notification,
):

    response = client.patch(
        f"/notifications/"
        f"{case_notification.notification_id}/read",
        headers={
            "Authorization": f"Bearer {admin_token}"
        },
    )

    assert response.status_code == 404

    db.session.refresh(case_notification)

    assert case_notification.read_at is None


def test_staff_can_mark_notification_read(
    client,
    staff_token,
    case_notification,
):

    headers = {
        "Authorization": f"Bearer {staff_token}"
    }

    response = client.patch(
        f"/notifications/"
        f"{case_notification.notification_id}/read",
        headers=headers,
    )

    assert response.status_code == 200

    data = response.get_json()

    assert data["is_read"] is True
    assert data["read_at"] is not None

    db.session.refresh(case_notification)

    assert case_notification.read_at is not None

    response = client.get(
        "/notifications/unread-count",
        headers=headers,
    )

    assert response.status_code == 200
    assert response.get_json()["unread_count"] == 0


def test_marking_notification_read_is_idempotent(
    client,
    staff_token,
    case_notification,
):

    headers = {
        "Authorization": f"Bearer {staff_token}"
    }

    path = (
        f"/notifications/"
        f"{case_notification.notification_id}/read"
    )

    first_response = client.patch(
        path,
        headers=headers,
    )

    second_response = client.patch(
        path,
        headers=headers,
    )

    assert first_response.status_code == 200
    assert second_response.status_code == 200

    assert (
        first_response.get_json()["read_at"]
        == second_response.get_json()["read_at"]
    )


@pytest.mark.parametrize(
    "query_string",
    [
        "?page=0",
        "?page=-1",
        "?page=abc",
        "?limit=0",
        "?limit=101",
    ],
)
def test_notification_inbox_rejects_invalid_pagination(
    client,
    staff_token,
    query_string,
):

    response = client.get(
        f"/notifications{query_string}",
        headers={
            "Authorization": f"Bearer {staff_token}"
        },
    )

    assert response.status_code == 400


@pytest.mark.parametrize(
    "method,path",
    [
        ("GET", "/notifications"),
        ("GET", "/notifications/unread-count"),
        ("PATCH", "/notifications/1/read"),
    ],
)
def test_inactive_user_cannot_access_notifications(
    client,
    inactive_token,
    method,
    path,
):

    response = client.open(
        path,
        method=method,
        headers={
            "Authorization": f"Bearer {inactive_token}"
        },
    )

    assert response.status_code == 403
