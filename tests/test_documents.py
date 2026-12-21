from io import BytesIO
import base64
import hashlib
import pytest

from sqlalchemy.exc import SQLAlchemyError

from app.extensions.extensions import db
from app.models.models import Document, Case, AuditLog
from app.services import documents as document_service

from app.config.constants import (
    MAX_DOCUMENT_SIZE,
    MAX_DOCUMENT_REQUEST_SIZE,
)


PNG_CONTENT = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwC"
    "AAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


def upload_png(client, case_id, token):

    return client.post(
        f"/cases/{case_id}/documents",
        headers={
            "Authorization": f"Bearer {token}"
        },
        data={
            "file": (
                BytesIO(PNG_CONTENT),
                "pixel.png",
                "image/png",
            )
        },
        content_type="multipart/form-data",
    )


@pytest.fixture()
def uploaded_document(client, new_case, staff_token):

    response = upload_png(
        client,
        new_case.case_id,
        staff_token,
    )

    assert response.status_code == 201

    return response.get_json()

def test_staff_can_upload_case_document(
    client,
    new_case,
    staff_token,
    staff_user,
):
    content = b"%PDF-1.4\nSynthetic test content\n%%EOF"

    response = client.post(
        f"/cases/{new_case.case_id}/documents",
        headers={
            "Authorization": f"Bearer {staff_token}"
        },
        data={
            "file": (
                BytesIO(content),
                "test_document.pdf",
                "application/pdf",
            ),
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 201

    data = response.get_json()

    assert data["case_id"] == new_case.case_id
    assert data["uploaded_by"] == staff_user.user_id

    assert data["original_filename"] == "test_document.pdf"
    assert data["content_type"] == "application/pdf"
    assert data["size_bytes"] == len(content)

    assert "document_id" in data
    assert "content" not in data

def test_case_without_documents_returns_empty_collection(
    client,
    new_case,
    staff_token,
):
    response = client.get(
        f"/cases/{new_case.case_id}/documents",
        headers={
            "Authorization": f"Bearer {staff_token}"
        },
    )

    assert response.status_code == 200

    data = response.get_json()

    assert data["items"] == []
    assert data["pagination"]["total_items"] == 0

def test_documents_require_authentication(
    client,
    new_case,
):
    response = client.get(
        f"/cases/{new_case.case_id}/documents"
    )

    assert response.status_code == 401


def test_download_preserves_document_content(
    client,
    new_case,
    staff_token,
    uploaded_document,
):
    document_id = uploaded_document["document_id"]

    response = client.get(
        f"/cases/{new_case.case_id}/documents/"
        f"{document_id}/download",
        headers={
            "Authorization": f"Bearer {staff_token}"
        },
    )

    assert response.status_code == 200

    assert response.data == PNG_CONTENT
    assert response.mimetype == "image/png"

    assert response.headers[
        "Content-Disposition"
    ].startswith("attachment;")

    assert "pixel.png" in response.headers[
        "Content-Disposition"
    ]

    assert response.cache_control.no_store
    assert response.cache_control.private

    assert response.headers[
        "X-Content-Type-Options"
    ] == "nosniff"

    assert hashlib.sha256(
        response.data
    ).hexdigest() == uploaded_document["sha256"]

    assert AuditLog.query.filter_by(
        action="case_document_uploaded",
        case_id=new_case.case_id,
        new_value=str(document_id),
    ).count() == 1

@pytest.mark.parametrize(
    "auth_state, expected_status",
    [
        ("missing", 401),
        ("inactive", 403),
    ],
)
def test_download_requires_active_authentication(
    client,
    new_case,
    uploaded_document,
    inactive_token,
    auth_state,
    expected_status,
):
    headers = {}

    if auth_state == "inactive":
        headers["Authorization"] = (
            f"Bearer {inactive_token}"
        )

    document_id = uploaded_document["document_id"]

    response = client.get(
        f"/cases/{new_case.case_id}/documents/"
        f"{document_id}/download",
        headers=headers,
    )

    assert response.status_code == expected_status


def test_download_rejects_wrong_case(
    client,
    new_case,
    staff_token,
    uploaded_document,
):
    other_case = Case(
        case_type="VAWA",
        case_status="open",
        case_stage="intake",
        client_id=new_case.client_id,
    )

    db.session.add(other_case)
    db.session.commit()

    document_id = uploaded_document["document_id"]

    response = client.get(
        f"/cases/{other_case.case_id}/documents/"
        f"{document_id}/download",
        headers={
            "Authorization": f"Bearer {staff_token}"
        },
    )

    assert response.status_code == 404

def test_download_rejects_soft_deleted_case(
    client,
    new_case,
    staff_token,
    uploaded_document,
):
    new_case.is_deleted = True
    db.session.commit()

    document_id = uploaded_document["document_id"]

    response = client.get(
        f"/cases/{new_case.case_id}/documents/"
        f"{document_id}/download",
        headers={
            "Authorization": f"Bearer {staff_token}"
        },
    )

    assert response.status_code == 404

    assert Document.query.count() == 1

def test_download_rejects_corrupted_content(
    client,
    new_case,
    staff_token,
    uploaded_document,
):
    document_id = uploaded_document["document_id"]

    document = db.session.get(
        Document,
        document_id,
    )

    document.content = (
        PNG_CONTENT[:-1]
        + bytes([PNG_CONTENT[-1] ^ 1])
    )

    db.session.commit()

    response = client.get(
        f"/cases/{new_case.case_id}/documents/"
        f"{document_id}/download",
        headers={
            "Authorization": f"Bearer {staff_token}"
        },
    )

    assert response.status_code == 500

    assert response.get_json()["error"] == (
        "Document integrity check failed"
    )

@pytest.mark.parametrize(
    "filename, mimetype, content, expected_status",
    [
        (
            "empty.pdf",
            "application/pdf",
            b"",
            400,
        ),
        (
            "document.exe",
            "application/octet-stream",
            b"executable",
            415,
        ),
        (
            "document.pdf",
            "image/png",
            PNG_CONTENT,
            415,
        ),
        (
            "document.pdf",
            "application/pdf",
            b"Not a PDF",
            415,
        ),
        (
            "../document.pdf",
            "application/pdf",
            b"%PDF-1.4",
            400,
        ),
        (
            "oversized.pdf",
            "application/pdf",
            b"%PDF-" + b"x" * MAX_DOCUMENT_SIZE,
            413,
        ),
        (
            "oversized_request.pdf",
            "application/pdf",
            b"%PDF-" + b"x" * MAX_DOCUMENT_REQUEST_SIZE,
            413,
        ),
    ],
    ids=[
        "empty-file",
        "unsupported-extension",
        "mime-mismatch",
        "invalid-signature",
        "unsafe-filename",
        "file-too-large",
        "request-too-large",
    ],
)
def test_upload_rejects_invalid_documents(
    client,
    new_case,
    staff_token,
    filename,
    mimetype,
    content,
    expected_status,
):
    response = client.post(
        f"/cases/{new_case.case_id}/documents",
        headers={
            "Authorization": f"Bearer {staff_token}"
        },
        data={
            "file": (
                BytesIO(content),
                filename,
                mimetype,
            )
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == expected_status

    assert Document.query.count() == 0

    assert AuditLog.query.filter_by(
        action="case_document_uploaded"
    ).count() == 0
def test_document_metadata_pagination(
    client,
    new_case,
    staff_token,
):
    first = upload_png(
        client, new_case.case_id, staff_token
    )

    second = upload_png(
        client, new_case.case_id, staff_token
    )

    assert first.status_code == 201
    assert second.status_code == 201

    response = client.get(
        f"/cases/{new_case.case_id}/documents"
        "?page=1&limit=1",
        headers={
            "Authorization": f"Bearer {staff_token}"
        },
    )

    assert response.status_code == 200

    data = response.get_json()

    assert len(data["items"]) == 1

    assert data["pagination"]["total_items"] == 2
    assert data["pagination"]["total_pages"] == 2

    assert data["items"][0]["document_id"] == (
        second.get_json()["document_id"]
    )

    assert "content" not in data["items"][0]