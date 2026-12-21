
import hashlib

from pathlib import Path

from sqlalchemy import select, func
from sqlalchemy.exc import SQLAlchemyError

from werkzeug.exceptions import (
    RequestEntityTooLarge,
    UnsupportedMediaType,
)

from app.extensions.extensions import db
from app.models.models import Case, Document, User

from app.config.constants import (
    AUDIT_ACTIONS,
    USER_ROLES,
    MAX_DOCUMENT_SIZE,
    ALLOWED_DOCUMENT_TYPES,
    DOCUMENT_SIGNATURES,
)

from app.services.audit_log import add_log


def get_authorized_actor(user_id):

    actor = db.session.get(User, user_id)

    if actor is None:
        return None, ({"error": "User not found"}, 404)

    if not actor.is_active:
        return None, ({"error": "User not active"}, 403)

    if actor.user_role not in USER_ROLES.values():
        return None, ({"error": "User not authorized"}, 403)

    return actor, None

def validate_document(file):
    """Validate an uploaded file and prepare its metadata."""

    if file is None:
        raise ValueError("A document file is required")

    filename = (file.filename or "").strip()

    if not 1 <= len(filename) <= 255:
        raise ValueError("Invalid filename length")

    if (
        "/" in filename
        or "\\" in filename
        or any(not char.isprintable() for char in filename)
    ):
        raise ValueError("Invalid filename")

    extension = Path(filename).suffix.lower()

    expected_type = ALLOWED_DOCUMENT_TYPES.get(extension)

    if expected_type is None:
        raise UnsupportedMediaType(
            "Unsupported document extension"
        )

    if file.mimetype != expected_type:
        raise UnsupportedMediaType(
            "Document media type mismatch"
        )

    content = file.stream.read(MAX_DOCUMENT_SIZE + 1)

    if not content:
        raise ValueError("Document is empty")

    if len(content) > MAX_DOCUMENT_SIZE:
        raise RequestEntityTooLarge(
            "Document exceeds maximum file size"
        )

    signature = DOCUMENT_SIGNATURES[expected_type]

    if not content.startswith(signature):
        raise UnsupportedMediaType(
            "Invalid document signature"
        )

    return {
        "original_filename": filename,
        "content_type": expected_type,
        "size_bytes": len(content),
        "sha256": hashlib.sha256(content).hexdigest(),
        "content": content,
    }



def add_document(case_id, file, user_id):
    """Persist a document and its audit event atomically."""

    if not 1 <= case_id <= 2_147_483_647:
        return {"error": "Case not found"}, 404

    try:

        actor, error = get_authorized_actor(user_id)

        if error is not None:
            return error

        try:
            validated = validate_document(file)

        except ValueError as exc:
            return {"error": str(exc)}, 400

        case = db.session.scalar(
            select(Case)
            .where(Case.case_id == case_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )

        if case is None or case.is_deleted is not False:
            db.session.rollback()

            return {"error": "Case not found"}, 404

        document = Document(
            **validated,
            case_id=case.case_id,
            uploaded_by=actor.user_id,
        )

        db.session.add(document)

        db.session.flush()

        add_log({
            "case_id": case.case_id,
            "user_id": actor.user_id,
            "action": AUDIT_ACTIONS[
                "CASE_DOCUMENT_UPLOADED"
            ],
            "old_value": None,
            "new_value": str(document.document_id),
        })

        result = document.serialize()

        db.session.commit()

        return result, 201

    except SQLAlchemyError:
        db.session.rollback()

        return {"error": "Database error"}, 500

    except Exception:
        db.session.rollback()
        raise


def get_documents(case_id, user_id, page=1, limit=10):
    """Retrieve paginated document metadata for a case."""

    try:
        page = int(page)
        limit = int(limit)

    except (TypeError, ValueError):
        return {"error": "Invalid pagination"}, 400

    if page < 1 or not 1 <= limit <= 100:
        return {"error": "Invalid pagination"}, 400

    if not 1 <= case_id <= 2_147_483_647:
        return {"error": "Case not found"}, 404

    try:

        actor, error = get_authorized_actor(user_id)

        if error is not None:
            return error

        case = db.session.get(
            Case,
            case_id,
            populate_existing=True,
        )

        if case is None or case.is_deleted is not False:
            return {"error": "Case not found"}, 404

        total_items = db.session.scalar(
            select(func.count())
            .select_from(Document)
            .where(Document.case_id == case_id)
        )

        total_pages = (total_items + limit - 1) // limit

        items = []

        if page <= total_pages:

            query = (
                select(Document)
                .where(Document.case_id == case_id)
                .order_by(
                    Document.created_at.desc(),
                    Document.document_id.desc(),
                )
                .limit(limit)
                .offset((page - 1) * limit)
            )

            documents = db.session.scalars(query).all()

            items = [
                document.serialize()
                for document in documents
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


def get_document_for_download(
    case_id,
    document_id,
    user_id,
):
    """Retrieve an authorized document and verify its integrity."""

    if not 1 <= case_id <= 2_147_483_647:
        return {"error": "Document not found"}, 404

    if not 1 <= document_id <= 2_147_483_647:
        return {"error": "Document not found"}, 404

    try:
        actor, error = get_authorized_actor(user_id)

        if error is not None:
            return error

        document = db.session.execute(
            select(
                Document.original_filename,
                Document.content_type,
                Document.size_bytes,
                Document.sha256,
                Document.content,
            )
            .join(Case, Case.case_id == Document.case_id)
            .where(
                Document.document_id == document_id,
                Document.case_id == case_id,
                Case.is_deleted.is_(False),
            )
        ).one_or_none()

        if document is None:
            return {"error": "Document not found"}, 404

        if (
            len(document.content) != document.size_bytes
            or hashlib.sha256(
                document.content
            ).hexdigest() != document.sha256
        ):
            return {"error": "Document integrity check failed"}, 500

        return {
            "filename": document.original_filename,
            "content_type": document.content_type,
            "content": document.content,
        }, 200

    except SQLAlchemyError:
        db.session.rollback()

        return {"error": "Database error"}, 500
