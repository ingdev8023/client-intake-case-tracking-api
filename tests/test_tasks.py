import pytest
from app.extensions.extensions import db
from app.models.models import Case, Task, AuditLog
from sqlalchemy.exc import SQLAlchemyError
from app.services import tasks


def test_admin_can_create_assigned_task(
    client,
    new_case,
    admin_token,
    admin_user,
    staff_user,
):
    response = client.post(
        f"/cases/{new_case.case_id}/tasks",
        headers={
            "Authorization": f"Bearer {admin_token}"
        },
        json={
            "task_title": "Collect documents",
            "task_description": "Contact the client.",
            "task_priority": "high",
            "assigned_to": staff_user.user_id,
            "due_date": "2027-01-15",
        },
    )

    assert response.status_code == 201

    data = response.get_json()

    assert data["task_status"] == "pending"
    assert data["task_priority"] == "high"
    assert data["case_id"] == new_case.case_id
    assert data["assigned_to"] == staff_user.user_id
    assert data["created_by"] == admin_user.user_id
    assert data["due_date"] == "2027-01-15"

    task = db.session.get(Task, data["task_id"])

    assert task is not None
    assert task.assigned_to == staff_user.user_id
    assert task.created_by == admin_user.user_id
    assert task.task_status == "pending"

    log = AuditLog.query.filter_by(
    case_id=new_case.case_id,
    action="case_task_created",
).one()

    assert log.user_id == admin_user.user_id
    assert log.new_value == str(task.task_id)
    assert log.old_value is None



def test_case_without_tasks_returns_empty_collection(
    client,
    new_case,
    staff_token,
):
    response = client.get(
        f"/cases/{new_case.case_id}/tasks",
        headers={
            "Authorization": f"Bearer {staff_token}"
        },
    )

    assert response.status_code == 200

    data = response.get_json()

    assert data["items"] == []
    assert data["pagination"]["total_items"] == 0



def test_staff_can_retrieve_empty_work_queue(
    client,
    staff_token,
):
    response = client.get(
        "/tasks",
        headers={
            "Authorization": f"Bearer {staff_token}"
        },
    )

    assert response.status_code == 200

    data = response.get_json()

    assert data["items"] == []
    assert data["pagination"]["total_items"] == 0

@pytest.mark.parametrize("assign_to_self", [True, False])
def test_staff_task_assignment_permissions(
    client,
    new_case,
    staff_user,
    staff_token,
    second_staff_user,
    assign_to_self,
):
    assigned_to = (
        staff_user.user_id
        if assign_to_self
        else second_staff_user.user_id
    )

    response = client.post(
        f"/cases/{new_case.case_id}/tasks",
        headers={
            "Authorization": f"Bearer {staff_token}"
        },
        json={
            "task_title": "Follow up",
            "task_description": "Contact client",
            "task_priority": "normal",
            "assigned_to": assigned_to,
        },
    )

    if assign_to_self:
        assert response.status_code == 201
        assert response.get_json()["due_date"] is None
        assert Task.query.count() == 1

    else:
        assert response.status_code == 403
        assert Task.query.count() == 0
        assert AuditLog.query.filter_by(
            action="case_task_created"
        ).count() == 0


def test_work_queue_enforces_ownership(
    client,
    new_case,
    admin_token,
    admin_user,
    staff_token,
    staff_user,
    second_staff_user,
):
    other_case = Case(
        case_type="VAWA",
        case_status="open",
        case_stage="intake",
        client_id=new_case.client_id,
    )

    db.session.add(other_case)
    db.session.flush()

    own_task = Task(
        task_title="My task",
        task_description="Test description",
        task_priority="high",
        task_status="pending",
        assigned_to=staff_user.user_id,
        created_by=admin_user.user_id,
        case_id=new_case.case_id,
    )

    other_task = Task(
        task_title="Another employee's task",
        task_description="Test description",
        task_priority="normal",
        task_status="pending",
        assigned_to=second_staff_user.user_id,
        created_by=admin_user.user_id,
        case_id=other_case.case_id,
    )

    db.session.add_all([own_task, other_task])
    db.session.commit()

    staff_headers = {
        "Authorization": f"Bearer {staff_token}"
    }

    response = client.get("/tasks", headers=staff_headers)

    assert response.status_code == 200

    data = response.get_json()

    assert data["pagination"]["total_items"] == 1

    assert [
        item["task_id"] for item in data["items"]
    ] == [own_task.task_id]

    # A staff member cannot override the ownership filter.
    response = client.get(
        "/tasks",
        headers=staff_headers,
        query_string={
            "assigned_to": second_staff_user.user_id,
        },
    )

    assert response.status_code == 403

    # Administrators can filter across multiple cases.
    response = client.get(
        "/tasks",
        headers={
            "Authorization": f"Bearer {admin_token}"
        },
        query_string={
            "status": "pending",
            "priority": "normal",
        },
    )

    assert response.status_code == 200

    assert [
        item["task_id"]
        for item in response.get_json()["items"]
    ] == [other_task.task_id]


@pytest.mark.parametrize(
    "invalid_fields",
    [
        {"task_priority": "urgent"},
        {"task_title": "   "},
        {"task_description": "x" * 501},
        {"due_date": "2027-02-30"},
        {"due_date": "15/01/2027"},
        {"assigned_to": True},
        {"task_status": "completed"},
        {"created_by": 999},
    ],
)
def test_create_task_rejects_invalid_input(
    client,
    new_case,
    admin_token,
    staff_user,
    invalid_fields,
):
    payload = {
        "task_title": "Collect documents",
        "task_description": "Contact the client",
        "task_priority": "normal",
        "assigned_to": staff_user.user_id,
    }

    payload.update(invalid_fields)

    response = client.post(
        f"/cases/{new_case.case_id}/tasks",
        headers={
            "Authorization": f"Bearer {admin_token}"
        },
        json=payload,
    )

    assert response.status_code == 400

    assert Task.query.count() == 0

    assert AuditLog.query.filter_by(
        action="case_task_created"
    ).count() == 0


def test_task_creation_rolls_back_on_audit_failure(
    client,
    new_case,
    admin_token,
    staff_user,
    monkeypatch,
):
    original_add_log = tasks.add_log

    def failed_audit(log_data):
        original_add_log(log_data)

        db.session.flush()

        raise SQLAlchemyError("Simulated audit failure")

    monkeypatch.setattr(
        tasks,
        "add_log",
        failed_audit,
    )

    response = client.post(
        f"/cases/{new_case.case_id}/tasks",
        headers={
            "Authorization": f"Bearer {admin_token}"
        },
        json={
            "task_title": "Collect documents",
            "task_description": "Contact the client",
            "task_priority": "high",
            "assigned_to": staff_user.user_id,
        },
    )

    assert response.status_code == 500

    assert Task.query.count() == 0

    assert AuditLog.query.filter_by(
        action="case_task_created"
    ).count() == 0

@pytest.fixture
def assigned_task(new_case, admin_user, staff_user):

    task = Task(
        task_title="Test operational task",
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
    "initial_status,new_status,role,expected_status",
    [
        ("pending", "in_progress", "staff", 200),
        ("in_progress", "pending", "staff", 200),
        ("in_progress", "completed", "staff", 200),
        ("pending", "completed", "staff", 409),
        ("completed", "pending", "admin", 409),
        ("cancelled", "pending", "admin", 409),
        ("pending", "cancelled", "staff", 403),
        ("pending", "cancelled", "admin", 200),
        ("in_progress", "cancelled", "admin", 200),
        ("pending", "pending", "staff", 200),
    ],
)
def test_task_status_transitions(
    client,
    assigned_task,
    admin_token,
    staff_token,
    initial_status,
    new_status,
    role,
    expected_status,
):
    assigned_task.task_status = initial_status
    db.session.commit()

    task_id = assigned_task.task_id
    original_timestamp = assigned_task.updated_at

    token = (
        admin_token if role == "admin" else staff_token
    )

    response = client.patch(
        f"/cases/{assigned_task.case_id}/tasks/{task_id}/status",
        headers={
            "Authorization": f"Bearer {token}"
        },
        json={"task_status": new_status},
    )

    assert response.status_code == expected_status

    task = db.session.get(
        Task, task_id, populate_existing=True
    )

    logs = AuditLog.query.filter_by(
        action="case_task_status_changed"
    ).all()

    if expected_status == 200:

        assert task.task_status == new_status

        if initial_status == new_status:
            assert len(logs) == 0
            assert task.updated_at == original_timestamp

        else:
            assert len(logs) == 1
            assert logs[0].old_value == (
                f"task:{task_id}:status:{initial_status}"
            )
            assert logs[0].new_value == (
                f"task:{task_id}:status:{new_status}"
            )

    else:
        assert task.task_status == initial_status
        assert len(logs) == 0
        assert task.updated_at == original_timestamp
def test_staff_cannot_update_another_users_task(
    client,
    assigned_task,
    second_staff_user,
    staff_token,
):
    assigned_task.assigned_to = second_staff_user.user_id
    db.session.commit()

    response = client.patch(
        f"/cases/{assigned_task.case_id}"
        f"/tasks/{assigned_task.task_id}/status",
        headers={
            "Authorization": f"Bearer {staff_token}"
        },
        json={"task_status": "in_progress"},
    )

    assert response.status_code == 403
    assert assigned_task.task_status == "pending"

    assert AuditLog.query.filter_by(
        action="case_task_status_changed"
    ).count() == 0


@pytest.mark.parametrize(
    "role,initial_status,same_assignee,expected_status",
    [
        ("admin", "pending", False, 200),
        ("admin", "in_progress", False, 200),
        ("staff", "pending", False, 403),
        ("admin", "completed", False, 409),
        ("admin", "cancelled", False, 409),
        ("admin", "pending", True, 200),
    ],
)
def test_task_reassignment(
    client,
    assigned_task,
    admin_token,
    staff_token,
    second_staff_user,
    role,
    initial_status,
    same_assignee,
    expected_status,
):
    assigned_task.task_status = initial_status
    db.session.commit()

    task_id = assigned_task.task_id
    original_creator = assigned_task.created_by
    original_assignee = assigned_task.assigned_to
    original_timestamp = assigned_task.updated_at

    new_assignee = (
        original_assignee
        if same_assignee
        else second_staff_user.user_id
    )

    token = (
        admin_token if role == "admin" else staff_token
    )

    response = client.patch(
        f"/cases/{assigned_task.case_id}"
        f"/tasks/{task_id}/assignment",
        headers={
            "Authorization": f"Bearer {token}"
        },
        json={"assigned_to": new_assignee},
    )

    assert response.status_code == expected_status

    task = db.session.get(
        Task, task_id, populate_existing=True
    )

    assert task.created_by == original_creator
    assert task.task_status == initial_status

    logs = AuditLog.query.filter_by(
        action="case_task_reassigned"
    ).all()

    if expected_status == 200 and not same_assignee:

        assert task.assigned_to == new_assignee
        assert len(logs) == 1
        assert logs[0].old_value == (
            f"task:{task_id}:assignee:{original_assignee}"
        )
        assert logs[0].new_value == (
            f"task:{task_id}:assignee:{new_assignee}"
        )

    else:
        assert task.assigned_to == original_assignee
        assert len(logs) == 0
        assert task.updated_at == original_timestamp


@pytest.mark.parametrize(
    "operation",
    ["status", "assignment"],
)
def test_task_update_rolls_back_on_audit_failure(
    client,
    assigned_task,
    admin_token,
    second_staff_user,
    monkeypatch,
    operation,
):
    task_id = assigned_task.task_id
    original_status = assigned_task.task_status
    original_assignee = assigned_task.assigned_to
    original_timestamp = assigned_task.updated_at

    original_add_log = tasks.add_log

    def failed_audit(log_data):
        original_add_log(log_data)
        db.session.flush()

        raise SQLAlchemyError("Simulated audit failure")

    monkeypatch.setattr(
        tasks,
        "add_log",
        failed_audit,
    )

    payload = (
        {"task_status": "in_progress"}
        if operation == "status"
        else {"assigned_to": second_staff_user.user_id}
    )

    response = client.patch(
        f"/cases/{assigned_task.case_id}"
        f"/tasks/{task_id}/{operation}",
        headers={
            "Authorization": f"Bearer {admin_token}"
        },
        json=payload,
    )

    assert response.status_code == 500

    task = db.session.get(
        Task, task_id, populate_existing=True
    )

    assert task.task_status == original_status
    assert task.assigned_to == original_assignee
    assert task.updated_at == original_timestamp

    assert AuditLog.query.filter(
        AuditLog.action.in_([
            "case_task_status_changed",
            "case_task_reassigned",
        ])
    ).count() == 0


@pytest.mark.parametrize(
    "operation",
    ["create", "history", "queue", "status", "assignment"],
)
@pytest.mark.parametrize(
    "auth_state,expected_status",
    [
        ("missing", (401,)),
        ("invalid", (401, 422)),
        ("inactive", (403,)),
    ],
)
def test_task_endpoints_require_authentication(
    client,
    assigned_task,
    inactive_token,
    operation,
    auth_state,
    expected_status,
):
    case_id = assigned_task.case_id
    task_id = assigned_task.task_id
    assignee = assigned_task.assigned_to

    base_url = f"/cases/{case_id}/tasks"

    operations = {
        "create": (
            "POST",
            base_url,
            {
                "task_title": "Test task",
                "task_description": "Test description",
                "task_priority": "normal",
                "assigned_to": assignee,
            },
        ),
        "history": ("GET", base_url, None),
        "queue": ("GET", "/tasks", None),
        "status": (
            "PATCH",
            f"{base_url}/{task_id}/status",
            {"task_status": "in_progress"},
        ),
        "assignment": (
            "PATCH",
            f"{base_url}/{task_id}/assignment",
            {"assigned_to": assignee},
        ),
    }

    method, url, payload = operations[operation]

    headers = {}

    if auth_state == "invalid":
        headers["Authorization"] = "Bearer invalid-token"

    elif auth_state == "inactive":
        headers["Authorization"] = f"Bearer {inactive_token}"

    response = client.open(
        url,
        method=method,
        headers=headers,
        json=payload,
    )

    assert response.status_code in expected_status

    task = db.session.get(
        Task, task_id, populate_existing=True
    )

    assert Task.query.count() == 1
    assert task.task_status == "pending"
    assert task.assigned_to == assignee

    assert AuditLog.query.filter(
        AuditLog.action.in_([
            "case_task_created",
            "case_task_status_changed",
            "case_task_reassigned",
        ])
    ).count() == 0


@pytest.mark.parametrize(
    "operation,payload",
    [
        ("status", {"task_status": "unknown"}),
        ("status", {
            "task_status": "in_progress",
            "created_by": 999,
        }),
        ("assignment", {"assigned_to": True}),
        ("assignment", {}),
    ],
)
def test_task_patch_rejects_invalid_payload(
    client,
    assigned_task,
    admin_token,
    operation,
    payload,
):
    task_id = assigned_task.task_id
    original_assignee = assigned_task.assigned_to
    original_timestamp = assigned_task.updated_at

    response = client.patch(
        f"/cases/{assigned_task.case_id}"
        f"/tasks/{task_id}/{operation}",
        headers={
            "Authorization": f"Bearer {admin_token}"
        },
        json=payload,
    )

    assert response.status_code == 400

    task = db.session.get(
        Task, task_id, populate_existing=True
    )

    assert task.task_status == "pending"
    assert task.assigned_to == original_assignee
    assert task.updated_at == original_timestamp

    assert AuditLog.query.filter(
        AuditLog.action.in_([
            "case_task_status_changed",
            "case_task_reassigned",
        ])
    ).count() == 0


@pytest.mark.parametrize("operation", ["create", "assignment"])
@pytest.mark.parametrize(
    "assignee_state,expected_status",
    [
        ("missing", 404),
        ("inactive", 400),
    ],
)
def test_task_rejects_ineligible_assignee(
    client,
    assigned_task,
    admin_token,
    second_staff_user,
    operation,
    assignee_state,
    expected_status,
):
    original_assignee = assigned_task.assigned_to

    if assignee_state == "inactive":
        second_staff_user.is_active = False
        db.session.commit()

        assignee = second_staff_user.user_id
    else:
        assignee = 2_147_483_647

    headers = {
        "Authorization": f"Bearer {admin_token}"
    }

    url = f"/cases/{assigned_task.case_id}/tasks"

    if operation == "create":

        response = client.post(
            url,
            headers=headers,
            json={
                "task_title": "Test task",
                "task_description": "Test description",
                "task_priority": "normal",
                "assigned_to": assignee,
            },
        )

    else:

        response = client.patch(
            f"{url}/{assigned_task.task_id}/assignment",
            headers=headers,
            json={"assigned_to": assignee},
        )

    assert response.status_code == expected_status
    assert Task.query.count() == 1

    task = db.session.get(
        Task,
        assigned_task.task_id,
        populate_existing=True,
    )

    assert task.assigned_to == original_assignee

    assert AuditLog.query.filter(
        AuditLog.action.in_([
            "case_task_created",
            "case_task_reassigned",
        ])
    ).count() == 0


@pytest.mark.parametrize("case_state", ["missing", "deleted"])
def test_tasks_reject_unavailable_cases(
    client,
    assigned_task,
    admin_token,
    new_case,
    case_state,
):
    if case_state == "deleted":
        new_case.is_deleted = True
        db.session.commit()

        case_id = new_case.case_id

    else:
        case_id = 2_147_483_647

    task_id = assigned_task.task_id
    assignee = assigned_task.assigned_to

    headers = {
        "Authorization": f"Bearer {admin_token}"
    }

    url = f"/cases/{case_id}/tasks"

    response = client.get(url, headers=headers)
    assert response.status_code == 404

    response = client.post(
        url,
        headers=headers,
        json={
            "task_title": "Test task",
            "task_description": "Test description",
            "task_priority": "normal",
            "assigned_to": assignee,
        },
    )
    assert response.status_code == 404

    response = client.patch(
        f"{url}/{task_id}/status",
        headers=headers,
        json={"task_status": "in_progress"},
    )
    assert response.status_code == 404

    response = client.patch(
        f"{url}/{task_id}/assignment",
        headers=headers,
        json={"assigned_to": assignee},
    )
    assert response.status_code == 404

    response = client.get("/tasks", headers=headers)

    assert response.status_code == 200

    expected_count = 0 if case_state == "deleted" else 1

    assert (
        response.get_json()["pagination"]["total_items"]
        == expected_count
    )

    assert Task.query.count() == 1

    task = db.session.get(
        Task, task_id, populate_existing=True
    )

    assert task.task_status == "pending"
    assert task.assigned_to == assignee


def test_task_cannot_be_modified_through_another_case(
    client,
    assigned_task,
    new_case,
    admin_token,
    second_staff_user,
):
    other_case = Case(
        case_type="VAWA",
        case_status="open",
        case_stage="intake",
        client_id=new_case.client_id,
    )

    db.session.add(other_case)
    db.session.commit()

    task_id = assigned_task.task_id
    original_assignee = assigned_task.assigned_to

    url = (
        f"/cases/{other_case.case_id}"
        f"/tasks/{task_id}"
    )

    headers = {
        "Authorization": f"Bearer {admin_token}"
    }

    response = client.patch(
        f"{url}/status",
        headers=headers,
        json={"task_status": "in_progress"},
    )

    assert response.status_code == 404

    response = client.patch(
        f"{url}/assignment",
        headers=headers,
        json={
            "assigned_to": second_staff_user.user_id
        },
    )

    assert response.status_code == 404

    task = db.session.get(
        Task, task_id, populate_existing=True
    )

    assert task.task_status == "pending"
    assert task.assigned_to == original_assignee
    assert task.case_id == new_case.case_id


def test_task_pagination_has_deterministic_order(
    client,
    assigned_task,
    staff_token,
):
    task_ids = [assigned_task.task_id]

    for index in range(4):

        task = Task(
            task_title=f"Task {index}",
            task_description="Pagination test",
            task_priority="normal",
            task_status="pending",
            assigned_to=assigned_task.assigned_to,
            created_by=assigned_task.created_by,
            case_id=assigned_task.case_id,
            created_at=assigned_task.created_at,
        )

        db.session.add(task)
        db.session.flush()

        task_ids.append(task.task_id)

    db.session.commit()

    expected_ids = sorted(task_ids, reverse=True)

    headers = {
        "Authorization": f"Bearer {staff_token}"
    }

    urls = [
        "/tasks",
        f"/cases/{assigned_task.case_id}/tasks",
    ]

    for url in urls:

        retrieved_ids = []

        for page in range(1, 4):

            response = client.get(
                url,
                headers=headers,
                query_string={
                    "page": page,
                    "limit": 2,
                },
            )

            assert response.status_code == 200

            data = response.get_json()

            assert data["pagination"]["total_items"] == 5
            assert data["pagination"]["total_pages"] == 3

            retrieved_ids.extend(
                item["task_id"]
                for item in data["items"]
            )

        assert retrieved_ids == expected_ids
        assert len(set(retrieved_ids)) == 5

@pytest.mark.parametrize(
    "query",
    [
        {"page": 0},
        {"limit": 101},
        {"status": "unknown"},
        {"priority": "urgent"},
    ],
)
def test_task_queue_rejects_invalid_filters(
    client,
    staff_token,
    query,
):
    response = client.get(
        "/tasks",
        headers={
            "Authorization": f"Bearer {staff_token}"
        },
        query_string=query,
    )

    assert response.status_code == 400

