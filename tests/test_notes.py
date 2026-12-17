import pytest

from sqlalchemy.exc import SQLAlchemyError
from app.extensions.extensions import db
from app.models.models import Note, AuditLog
from app.services import notes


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

