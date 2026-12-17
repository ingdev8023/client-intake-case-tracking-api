import pytest

from sqlalchemy.exc import SQLAlchemyError
from app.extensions.extensions import db
from app.models.models import Note, AuditLog, Case
from app.services import notes
from datetime import datetime

def test_staff_can_create_case_note(
    client,
    new_case,
    staff_token,
    staff_user,
):
    response = client.post(
        f"/cases/{new_case.case_id}/notes",
        headers={
            "Authorization": f"Bearer {staff_token}"
        },
        json={
            "note_title": "Client contacted",
            "note_content": "Follow-up required.",
        },
    )

    assert response.status_code == 201

    data = response.get_json()

    assert data["case_id"] == new_case.case_id
    assert data["created_by"] == staff_user.user_id
    assert data["note_title"] == "Client contacted"
    assert data["note_content"] == "Follow-up required."

    note = db.session.get(Note, data["note_id"])

    assert note is not None
    assert note.case_id == new_case.case_id
    assert note.created_by == staff_user.user_id

    log = AuditLog.query.filter_by(
        case_id=new_case.case_id,
        action="case_note_created",
        ).one()
    
    assert log.user_id == staff_user.user_id
    assert log.new_value == str(note.note_id)
    assert log.old_value is None


def test_case_without_notes_returns_empty_history(
    client,
    new_case,
    staff_token,
):
    response = client.get(
        f"/cases/{new_case.case_id}/notes",
        headers={
            "Authorization": f"Bearer {staff_token}"
        },
    )

    assert response.status_code == 200

    data = response.get_json()

    assert data["items"] == []
    assert data["pagination"]["total_items"] == 0

    



@pytest.mark.parametrize(
    "payload",
    [
        None,
        [],
        {},
        {"note_title": "Missing content"},
        {
            "note_title": 123,
            "note_content": "Valid content",
        },
        {
            "note_title": "   ",
            "note_content": "Valid content",
        },
        {
            "note_title": "x" * 121,
            "note_content": "Valid content",
        },
        {
            "note_title": "Valid title",
            "note_content": "x" * 501,
        },
        {
            "note_title": "Valid title",
            "note_content": "Valid content",
            "created_by": 999,
        },
        {
            "note_title": "Valid title",
            "note_content": "Valid content",
            "case_id": 999,
        },
    ],
)
def test_create_note_rejects_invalid_input(
    client,
    new_case,
    staff_token,
    payload,
):
    response = client.post(
        f"/cases/{new_case.case_id}/notes",
        headers={
            "Authorization": f"Bearer {staff_token}"
        },
        json=payload,
    )

    assert response.status_code == 400

    assert Note.query.count() == 0

    assert AuditLog.query.filter_by(
        action="case_note_created"
    ).count() == 0



def test_note_creation_rolls_back_on_audit_failure(
    client,
    new_case,
    staff_token,
    monkeypatch,
):
    original_add_log = notes.add_log

    def failed_audit(log_data):
        original_add_log(log_data)

        db.session.flush()

        raise SQLAlchemyError(
            "Simulated audit failure"
        )

    monkeypatch.setattr(
        notes,
        "add_log",
        failed_audit,
    )

    response = client.post(
        f"/cases/{new_case.case_id}/notes",
        headers={
            "Authorization": f"Bearer {staff_token}"
        },
        json={
            "note_title": "Client contacted",
            "note_content": "Follow-up required.",
        },
    )

    assert response.status_code == 500

    assert Note.query.count() == 0

    assert AuditLog.query.filter_by(
        action="case_note_created"
    ).count() == 0


def test_get_notes_filters_orders_and_paginates(
    client,
    new_case,
    staff_token,
    staff_user,
):
    other_case = Case(
        case_type="VAWA",
        case_status="open",
        case_stage="intake",
        client_id=new_case.client_id,
    )

    db.session.add(other_case)
    db.session.flush()

    older_time = datetime(2026, 12, 16, 10, 0)
    newer_time = datetime(2026, 12, 17, 10, 0)

    first = Note(
        note_title="First recent note",
        note_content="Test content",
        case_id=new_case.case_id,
        created_by=staff_user.user_id,
        created_at=newer_time,
    )

    second = Note(
        note_title="Second recent note",
        note_content="Test content",
        case_id=new_case.case_id,
        created_by=staff_user.user_id,
        created_at=newer_time,
    )

    older = Note(
        note_title="Older note",
        note_content="Test content",
        case_id=new_case.case_id,
        created_by=staff_user.user_id,
        created_at=older_time,
    )

    unrelated = Note(
        note_title="Different case note",
        note_content="Test content",
        case_id=other_case.case_id,
        created_by=staff_user.user_id,
        created_at=newer_time,
    )

    db.session.add_all([
        first,
        second,
        older,
        unrelated,
    ])

    db.session.commit()

    url = f"/cases/{new_case.case_id}/notes"

    headers = {
        "Authorization": f"Bearer {staff_token}"
    }

    response = client.get(
        url,
        headers=headers,
        query_string={"page": 1, "limit": 2},
    )

    assert response.status_code == 200

    data = response.get_json()

    assert [
        item["note_id"]
        for item in data["items"]
    ] == [second.note_id, first.note_id]

    assert data["pagination"] == {
        "page": 1,
        "limit": 2,
        "total_items": 3,
        "total_pages": 2,
    }

    response = client.get(
        url,
        headers=headers,
        query_string={"page": 2, "limit": 2},
    )

    assert response.status_code == 200

    assert [
        item["note_id"]
        for item in response.get_json()["items"]
    ] == [older.note_id]

    response = client.get(
        url,
        headers=headers,
        query_string={"page": 3, "limit": 2},
    )

    assert response.status_code == 200
    assert response.get_json()["items"] == []

@pytest.mark.parametrize(
    "query_string",
    [
        {"page": 0},
        {"page": -1},
        {"page": "abc"},
        {"limit": 0},
        {"limit": 101},
        {"limit": "1.5"},
    ],
)
def test_get_notes_rejects_invalid_pagination(
    client,
    new_case,
    staff_token,
    query_string,
):
    response = client.get(
        f"/cases/{new_case.case_id}/notes",
        headers={
            "Authorization": f"Bearer {staff_token}"
        },
        query_string=query_string,
    )

    assert response.status_code == 400


@pytest.mark.parametrize(
    "case_state",
    ["missing", "deleted"],
)
def test_get_notes_rejects_unavailable_case(
    client,
    new_case,
    staff_token,
    case_state,
):
    if case_state == "deleted":
        new_case.is_deleted = True
        db.session.commit()

        case_id = new_case.case_id

    else:
        case_id = new_case.case_id + 10000

    response = client.get(
        f"/cases/{case_id}/notes",
        headers={
            "Authorization": f"Bearer {staff_token}"
        },
    )

    assert response.status_code == 404


@pytest.mark.parametrize("method", ["GET", "POST"])
@pytest.mark.parametrize(
    "auth_state, expected_status",
    [
        ("missing", (401,)),
        ("invalid", (401, 422)),
        ("inactive", (403,)),
    ],
)
def test_notes_require_active_authentication(
    client,
    new_case,
    inactive_token,
    method,
    auth_state,
    expected_status,
):
    headers = {}

    if auth_state == "invalid":
        headers["Authorization"] = "Bearer invalid-token"

    elif auth_state == "inactive":
        headers["Authorization"] = f"Bearer {inactive_token}"

    response = client.open(
        f"/cases/{new_case.case_id}/notes",
        method=method,
        headers=headers,
        json={
            "note_title": "Unauthorized note",
            "note_content": "Test content",
        },
    )

    assert response.status_code in expected_status

    assert Note.query.count() == 0

    assert AuditLog.query.filter_by(
        action="case_note_created"
    ).count() == 0


def test_admin_can_create_and_retrieve_notes(
    client,
    new_case,
    admin_token,
    admin_user,
):
    url = f"/cases/{new_case.case_id}/notes"

    headers = {
        "Authorization": f"Bearer {admin_token}"
    }

    response = client.post(
        url,
        headers=headers,
        json={
            "note_title": "Administrative review",
            "note_content": "Review completed.",
        },
    )

    assert response.status_code == 201

    created_note = response.get_json()

    assert created_note["created_by"] == admin_user.user_id

    response = client.get(url, headers=headers)

    assert response.status_code == 200

    assert response.get_json()["items"] == [created_note]


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_notes_reject_unsupported_roles(
    client,
    new_case,
    staff_token,
    staff_user,
    method,
):
    staff_user.user_role = "unsupported"
    db.session.commit()

    response = client.open(
        f"/cases/{new_case.case_id}/notes",
        method=method,
        headers={
            "Authorization": f"Bearer {staff_token}"
        },
        json={
            "note_title": "Test note",
            "note_content": "Test content",
        },
    )

    assert response.status_code == 403

    assert Note.query.count() == 0


@pytest.mark.parametrize(
    "case_state",
    ["missing", "deleted"],
)
def test_create_note_rejects_unavailable_case(
    client,
    new_case,
    staff_token,
    case_state,
):
    if case_state == "deleted":
        new_case.is_deleted = True
        db.session.commit()

        case_id = new_case.case_id

    else:
        case_id = new_case.case_id + 10000

    response = client.post(
        f"/cases/{case_id}/notes",
        headers={
            "Authorization": f"Bearer {staff_token}"
        },
        json={
            "note_title": "Test note",
            "note_content": "Test content",
        },
    )

    assert response.status_code == 404

    assert Note.query.count() == 0

    assert AuditLog.query.filter_by(
        action="case_note_created"
    ).count() == 0

def test_create_note_accepts_maximum_field_lengths(
    client,
    new_case,
    staff_token,
):
    response = client.post(
        f"/cases/{new_case.case_id}/notes",
        headers={
            "Authorization": f"Bearer {staff_token}"
        },
        json={
            "note_title": "  " + "x" * 120 + "  ",
            "note_content": "  " + "y" * 500 + "  ",
        },
    )

    assert response.status_code == 201

    data = response.get_json()

    assert data["note_title"] == "x" * 120
    assert data["note_content"] == "y" * 500
    assert data["created_at"].endswith("Z")
