from app.models.models import Notification, Task, AuditLog
from app.services import tasks
from sqlalchemy.exc import SQLAlchemyError
from app.models.models import Case
from app.services import cases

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


def test_case_creation_notification_fanout(
    client,
    new_client,
    admin_user,
    admin_token,
    staff_user,
    second_staff_user,
):
    response = client.post(
        "/cases",
        headers={
            "Authorization": f"Bearer {admin_token}"
        },
        json={
            "case_type": "VAWA",
            "case_status": "open",
            "case_stage": "intake",
            "client_id": new_client.client_id,
            "assigned_user_ids": [
                admin_user.user_id,
                staff_user.user_id,
                second_staff_user.user_id,
            ],
        },
    )

    assert response.status_code == 201

    case_id = response.get_json()["case_id"]

    notifications = Notification.query.all()

    assert len(notifications) == 2

    assert {
        notification.recipient_id
        for notification in notifications
    } == {
        staff_user.user_id,
        second_staff_user.user_id,
    }

    for notification in notifications:

        assert notification.case_id == case_id
        assert notification.actor_id == admin_user.user_id
        assert notification.event_type == "case_assigned"
        assert notification.task_id is None
        assert notification.read_at is None


def test_existing_case_assignment_notification_lifecycle(
    client,
    new_case,
    admin_token,
    staff_user,
    second_staff_user,
):
    case_id = new_case.case_id

    new_case.assigned_users.append(staff_user)

    db.session.commit()

    headers = {
        "Authorization": f"Bearer {admin_token}"
    }

    path = f"/cases/{case_id}/users"

    # Add one new member and retain an existing member.
    response = client.patch(
        path,
        headers=headers,
        json={
            "action": "add",
            "user_assigned_ids": [
                staff_user.user_id,
                second_staff_user.user_id,
            ],
        },
    )

    assert response.status_code == 200

    notification = Notification.query.one()

    assert notification.recipient_id == (
        second_staff_user.user_id
    )

    assert notification.case_id == case_id
    assert notification.event_type == "case_assigned"
    assert notification.task_id is None

    # Repeat an unchanged assignment.
    response = client.patch(
        path,
        headers=headers,
        json={
            "action": "add",
            "user_assigned_ids": [
                second_staff_user.user_id
            ],
        },
    )

    assert response.status_code == 400
    assert Notification.query.count() == 1

    # Remove the member.
    response = client.patch(
        path,
        headers=headers,
        json={
            "action": "delete",
            "user_assigned_ids": [
                second_staff_user.user_id
            ],
        },
    )

    assert response.status_code == 200
    assert Notification.query.count() == 1

    # Genuine reassignment is a new business event.
    response = client.patch(
        path,
        headers=headers,
        json={
            "action": "add",
            "user_assigned_ids": [
                second_staff_user.user_id
            ],
        },
    )

    assert response.status_code == 200
    assert Notification.query.count() == 2

@pytest.mark.parametrize("operation", ["create", "add"])
def test_inactive_case_assignee_generates_no_notifications(
    client,
    new_client,
    new_case,
    admin_token,
    inactive_user,
    staff_user,
    operation,
):
    headers = {
        "Authorization": f"Bearer {admin_token}"
    }

    if operation == "create":

        response = client.post(
            "/cases",
            headers=headers,
            json={
                "case_type": "VAWA",
                "case_status": "open",
                "case_stage": "intake",
                "client_id": new_client.client_id,
                "assigned_user_ids": [
                    staff_user.user_id,
                    inactive_user.user_id,
                ],
            },
        )

    else:

        response = client.patch(
            f"/cases/{new_case.case_id}/users",
            headers=headers,
            json={
                "action": "add",
                "user_assigned_ids": [
                    staff_user.user_id,
                    inactive_user.user_id,
                ],
            },
        )

    assert response.status_code == 404
    assert Notification.query.count() == 0
    assert Case.query.count() == 1

@pytest.mark.parametrize("operation", ["create", "add"])
def test_notification_failure_rolls_back_case_operation(
    client,
    new_client,
    new_case,
    admin_token,
    staff_user,
    second_staff_user,
    monkeypatch,
    operation,
):
    case_id = new_case.case_id

    original_case_count = Case.query.count()
    original_audit_count = AuditLog.query.count()

    original_members = {
        user.user_id
        for user in new_case.assigned_users
    }

    original_create_notification = (
        cases.create_notification
    )

    def failed_notification(*args, **kwargs):

        original_create_notification(*args, **kwargs)

        db.session.flush()

        raise SQLAlchemyError(
            "Simulated notification failure"
        )

    monkeypatch.setattr(
        cases,
        "create_notification",
        failed_notification,
    )

    headers = {
        "Authorization": f"Bearer {admin_token}"
    }

    recipients = [
        staff_user.user_id,
        second_staff_user.user_id,
    ]

    if operation == "create":

        response = client.post(
            "/cases",
            headers=headers,
            json={
                "case_type": "VAWA",
                "case_status": "open",
                "case_stage": "intake",
                "client_id": new_client.client_id,
                "assigned_user_ids": recipients,
            },
        )

    else:

        response = client.patch(
            f"/cases/{case_id}/users",
            headers=headers,
            json={
                "action": "add",
                "user_assigned_ids": recipients,
            },
        )

    assert response.status_code == 500

    assert Case.query.count() == original_case_count

    assert AuditLog.query.count() == original_audit_count

    assert Notification.query.count() == 0

    case = db.session.get(
        Case,
        case_id,
        populate_existing=True,
    )

    db.session.expire(case, ["assigned_users"])

    assert {
        user.user_id
        for user in case.assigned_users
    } == original_members
