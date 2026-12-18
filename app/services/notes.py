from sqlalchemy import select, func
from sqlalchemy.exc import SQLAlchemyError

from app.extensions.extensions import db
from app.models.models import Case, Note, User
from app.config.constants import AUDIT_ACTIONS, USER_ROLES
from app.services.audit_log import add_log


def validate_note_data(note_data):
    """Validate and normalize client-supplied note data."""

    if not isinstance(note_data, dict):
        raise ValueError("Invalid JSON object")

    fields = {
        "note_title": 120,
        "note_content": 500,
    }

    if set(note_data) != set(fields):
        raise ValueError(
            "Only note_title and note_content are required"
        )

    validated = {}

    for field, max_length in fields.items():
        value = note_data[field]

        if not isinstance(value, str):
            raise ValueError(f"{field} must be a string")

        value = value.strip()

        if not 1 <= len(value) <= max_length:
            raise ValueError(
                f"{field} must contain "
                f"1 to {max_length} characters"
            )

        if "\x00" in value:
            raise ValueError(f"{field} contains invalid characters")

        validated[field] = value

    return validated


def add_note(case_id, note_data, user_id):
    """Create a case note and its audit event atomically."""

    try:
        validated = validate_note_data(note_data)

    except ValueError as exc:
        return {"error": str(exc)}, 400

    try:
        user = db.session.get(User, user_id)

        if user is None:
            return {"error": "User not found"}, 404

        if not user.is_active:
            return {"error": "User not active"}, 403

        if user.user_role not in USER_ROLES.values():
            return {"error": "User not authorized"}, 403

        case = db.session.scalar(
            select(Case)
            .where(Case.case_id == case_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )

        if case is None or case.is_deleted:
            db.session.rollback()

            return {"error": "Case not found"}, 404

        note = Note(
            note_title=validated["note_title"],
            note_content=validated["note_content"],
            case_id=case.case_id,
            created_by=user.user_id,
        )

        db.session.add(note)

        db.session.flush()

        add_log({
            "case_id": case.case_id,
            "user_id": user.user_id,
            "action": AUDIT_ACTIONS["CASE_NOTE_CREATED"],
            "old_value": None,
            "new_value": str(note.note_id),
        })

        result = note.serialize()

        db.session.commit()

        return result, 201

    except SQLAlchemyError:
        db.session.rollback()

        return {"error": "Database error"}, 500



def get_notes(case_id, user_id, page=1, limit=10):
    """Retrieve a paginated history of notes for a case."""

    try:
        page = int(page)
        limit = int(limit)

    except (TypeError, ValueError):
        return {
            "error": "page and limit must be integers"
        }, 400

    if page < 1:
        return {
            "error": "page must be greater than 0"
        }, 400

    if not 1 <= limit <= 100:
        return {
            "error": "limit must be between 1 and 100"
        }, 400

    try:
        user = db.session.get(User, user_id)

        if user is None:
            return {"error": "User not found"}, 404

        if not user.is_active:
            return {"error": "User not active"}, 403

        if user.user_role not in USER_ROLES.values():
            return {"error": "User not authorized"}, 403

        case = db.session.get(Case, case_id)

        if case is None or case.is_deleted:
            return {"error": "Case not found"}, 404

        count_query = (
            select(func.count())
            .select_from(Note)
            .where(Note.case_id == case_id)
        )

        total_items = db.session.scalar(count_query)

        total_pages = (total_items + limit - 1) // limit

        items = []

        if page <= total_pages:
            query = (
                select(Note)
                .where(Note.case_id == case_id)
                .order_by(
                    Note.created_at.desc(),
                    Note.note_id.desc(),
                )
                .limit(limit)
                .offset((page - 1) * limit)
            )

            notes = db.session.scalars(query).all()

            items = [
                note.serialize()
                for note in notes
            ]

        return {
            "items": items,
            "pagination": {
                "page": page,
                "limit": limit,
                "total_items": total_items,
                "total_pages": total_pages,
            },
        }, 200

    except SQLAlchemyError:
        db.session.rollback()

        return {"error": "Database error"}, 500


