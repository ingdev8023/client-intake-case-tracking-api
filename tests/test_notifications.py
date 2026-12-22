from app.models.models import Notification, Task, AuditLog
from app.services import tasks
from sqlalchemy.exc import SQLAlchemyError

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


@pytest.mark.parametrize(
    "role,target,expected_status,expected_count",
    [
        ("admin", "staff", 201, 1),
        ("admin", "admin", 201, 0),
        ("staff", "staff", 201, 0),
        ("staff", "other_staff", 403, 0),
    ],
)
def test_task_creation_notifications(
    client,
    new_case,
    admin_user,
    admin_token,
    staff_user,
    staff_token,
    second_staff_user,
    role,
    target,
    expected_status,
    expected_count,
):
    users = {
        "admin": admin_user,
        "staff": staff_user,
        "other_staff": second_staff_user,
    }

    tokens = {
        "admin": admin_token,
        "staff": staff_token,
    }

    actor_id = users[role].user_id
    recipient_id = users[target].user_id
    case_id = new_case.case_id

    response = client.post(
        f"/cases/{case_id}/tasks",
        headers={
            "Authorization": f"Bearer {tokens[role]}"
        },
        json={
            "task_title": "Collect documents",
            "task_description": "Contact the client",
            "task_priority": "normal",
            "assigned_to": recipient_id,
        },
    )

    assert response.status_code == expected_status
    assert Notification.query.count() == expected_count

    if expected_count:
        notification = Notification.query.one()

        assert notification.recipient_id == recipient_id
        assert notification.actor_id == actor_id
        assert notification.case_id == case_id
        assert notification.task_id == (
            response.get_json()["task_id"]
        )
        assert notification.event_type == "task_assigned"
        assert notification.read_at is None

@pytest.fixture()
def notification_task(
    new_case,
    admin_user,
    staff_user,
):
    task = Task(
        task_title="Test assignment",
        task_description="Test description",
        task_priority="normal",
        task_status="pending",
        assigned_to=staff_user.user_id,
        created_by=admin_user.user_id,
        case_id=new_case.case_id,
    )

    db.session.add(task)
    db.session.commit()

    return task

@pytest.mark.parametrize(
    "role,target,expected_status,expected_count",
    [
        ("admin", "other_staff", 200, 1),
        ("admin", "staff", 200, 0),
        ("admin", "admin", 200, 0),
        ("staff", "other_staff", 403, 0),
    ],
)
def test_task_reassignment_notifications(
    client,
    notification_task,
    admin_user,
    admin_token,
    staff_user,
    staff_token,
    second_staff_user,
    role,
    target,
    expected_status,
    expected_count,
):
    users = {
        "admin": admin_user,
        "staff": staff_user,
        "other_staff": second_staff_user,
    }

    tokens = {
        "admin": admin_token,
        "staff": staff_token,
    }

    actor_id = users[role].user_id
    recipient_id = users[target].user_id
    task_id = notification_task.task_id
    case_id = notification_task.case_id

    path = (
        f"/cases/{case_id}/tasks/"
        f"{task_id}/assignment"
    )

    headers = {
        "Authorization": f"Bearer {tokens[role]}"
    }

    payload = {"assigned_to": recipient_id}

    response = client.patch(
        path,
        headers=headers,
        json=payload,
    )

    assert response.status_code == expected_status
    assert Notification.query.count() == expected_count

    if expected_count:
        notification = Notification.query.one()

        assert notification.recipient_id == recipient_id
        assert notification.actor_id == actor_id
        assert notification.task_id == task_id
        assert notification.case_id == case_id
        assert notification.event_type == "task_reassigned"

    if expected_status == 200:
        # Repeat the exact same assignment.
        response = client.patch(
            path,
            headers=headers,
            json=payload,
        )

        assert response.status_code == 200
        assert Notification.query.count() == expected_count

@pytest.mark.parametrize(
    "operation",
    ["create", "reassign"],
)
def test_notification_failure_rolls_back_task_operation(
    client,
    notification_task,
    admin_token,
    second_staff_user,
    monkeypatch,
    operation,
):
    task_id = notification_task.task_id
    case_id = notification_task.case_id
    original_assignee = notification_task.assigned_to
    original_updated_at = notification_task.updated_at
    original_task_count = Task.query.count()
    original_audit_count = AuditLog.query.count()

    original_create_notification = (
        tasks.create_notification
    )

    def failed_notification(*args, **kwargs):
        original_create_notification(*args, **kwargs)

        db.session.flush()

        raise SQLAlchemyError(
            "Simulated notification failure"
        )

    monkeypatch.setattr(
        tasks,
        "create_notification",
        failed_notification,
    )

    headers = {
        "Authorization": f"Bearer {admin_token}"
    }

    if operation == "create":
        response = client.post(
            f"/cases/{case_id}/tasks",
            headers=headers,
            json={
                "task_title": "New task",
                "task_description": "Test rollback",
                "task_priority": "normal",
                "assigned_to": second_staff_user.user_id,
            },
        )

    else:
        response = client.patch(
            f"/cases/{case_id}/tasks/"
            f"{task_id}/assignment",
            headers=headers,
            json={
                "assigned_to": second_staff_user.user_id
            },
        )

    assert response.status_code == 500

    assert Task.query.count() == original_task_count
    assert AuditLog.query.count() == original_audit_count
    assert Notification.query.count() == 0

    task = db.session.get(
        Task,
        task_id,
        populate_existing=True,
    )

    assert task.assigned_to == original_assignee
    assert task.updated_at == original_updated_at
