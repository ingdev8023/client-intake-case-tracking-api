
import base64
import hashlib
import secrets

from datetime import date
from getpass import getpass
from io import BytesIO

from flask_jwt_extended import create_access_token
from flask_migrate import upgrade, downgrade
from sqlalchemy import URL, inspect, text

from app import create_app
from app.extensions.extensions import db
from app.models.models import Client, Case, User


DATABASE = "client_intake_documents_test"
ROLE = "client_perf_user"

BASE_REVISION = "a108c4e02b01"
DOCUMENT_REVISION = "a111c4e03b01"

CONTENT = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwC"
    "AAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)

EXPECTED_HASH = hashlib.sha256(CONTENT).hexdigest()


database_url = URL.create(
    "postgresql+psycopg2",
    username=ROLE,
    password=getpass("PostgreSQL test role password: "),
    host="127.0.0.1",
    port=5432,
    database=DATABASE,
)


app = create_app({
    "SQLALCHEMY_DATABASE_URI": database_url,
    "JWT_SECRET_KEY": secrets.token_hex(32),
    "TESTING": True,
})


with app.app_context():

    # 1. Verify the isolated database.

    with db.engine.connect() as conn:

        identity = conn.execute(
            text("SELECT current_database(), current_user")
        ).one()

        if tuple(identity) != (DATABASE, ROLE):
            raise RuntimeError("Unsafe database connection")

    if inspect(db.engine).get_table_names():
        raise RuntimeError("Expected an empty database")

    print("PASS: Isolated database verified")

    # 2. Apply the previous schema.

    upgrade(revision=BASE_REVISION)

    assert not inspect(db.engine).has_table("documents")

    print("PASS: Previous schema verified")

    # 3. Validate the new migration.

    upgrade(revision=DOCUMENT_REVISION)

    assert inspect(db.engine).has_table("documents")

    print("PASS: Documents migration applied")

    # 4. Test the downgrade before inserting data.

    downgrade(revision=BASE_REVISION)

    assert not inspect(db.engine).has_table("documents")

    print("PASS: Documents downgrade completed")

    # 5. Reapply the migration.

    upgrade(revision=DOCUMENT_REVISION)

    inspector = inspect(db.engine)

    columns = {
        column["name"]: column
        for column in inspector.get_columns("documents")
    }

    assert str(columns["content"]["type"]) == "BYTEA"

    assert len(columns) == 9

    assert all(
        not column["nullable"]
        for column in columns.values()
    )

    checks = {
        constraint["name"]
        for constraint in inspector.get_check_constraints(
            "documents"
        )
    }

    assert "ck_documents_size" in checks

    indexes = {
        index["name"]: index["column_names"]
        for index in inspector.get_indexes("documents")
    }

    assert indexes["ix_documents_case_created_id"] == [
        "case_id", "created_at", "document_id"
    ]

    assert len(
        inspector.get_foreign_keys("documents")
    ) == 2

    print("PASS: PostgreSQL BYTEA schema verified")
    print("PASS: Constraints and index verified")

    # 6. Create synthetic business records.

    staff = User(
        user_name="Document Test Staff",
        user_email="documents-staff@example.com",
        user_role="staff",
        user_password=secrets.token_hex(32),
        is_active=True,
    )

    customer = Client(
        client_first_name="Synthetic",
        client_lastname="Customer",
        client_phone="555-0100",
        client_email="documents-client@example.com",
        client_address="Test address",
        client_date_of_birth=date(1990, 1, 1),
    )

    db.session.add_all([staff, customer])
    db.session.flush()

    case = Case(
        case_type="VAWA",
        case_status="open",
        case_stage="intake",
        client_id=customer.client_id,
    )

    db.session.add(case)
    db.session.flush()

    case_id = case.case_id
    user_id = staff.user_id

    db.session.commit()
    db.session.remove()

    token = create_access_token(identity=str(user_id))

    headers = {
        "Authorization": f"Bearer {token}"
    }

    client = app.test_client()

    # 7. Upload a document through the API.

    response = client.post(
        f"/cases/{case_id}/documents",
        headers=headers,
        data={
            "file": (
                BytesIO(CONTENT),
                "recovery-test.png",
                "image/png",
            )
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 201

    document = response.get_json()
    document_id = document["document_id"]

    assert document["sha256"] == EXPECTED_HASH
    assert document["size_bytes"] == len(CONTENT)

    print("PASS: PostgreSQL document upload")

    # 8. Retrieve metadata.

    response = client.get(
        f"/cases/{case_id}/documents",
        headers=headers,
    )

    assert response.status_code == 200

    items = response.get_json()["items"]

    assert len(items) == 1
    assert items[0]["document_id"] == document_id
    assert "content" not in items[0]

    print("PASS: Document metadata retrieval")

    # 9. Download the actual binary content.

    response = client.get(
        f"/cases/{case_id}/documents/"
        f"{document_id}/download",
        headers=headers,
    )

    assert response.status_code == 200
    assert response.data == CONTENT

    assert hashlib.sha256(
        response.data
    ).hexdigest() == EXPECTED_HASH

    print("PASS: Binary round-trip verified")

    # 10. Independently inspect persisted data.

    with db.engine.connect() as conn:

        stored = conn.execute(
            text("""
                SELECT
                    content,
                    size_bytes,
                    sha256
                FROM documents
                WHERE document_id = :document_id
            """),
            {"document_id": document_id},
        ).one()

        assert bytes(stored.content) == CONTENT
        assert stored.size_bytes == len(CONTENT)
        assert stored.sha256 == EXPECTED_HASH

        audit_count = conn.scalar(
            text("""
                SELECT COUNT(*)
                FROM audit_log
                WHERE action = 'case_document_uploaded'
                  AND case_id = :case_id
                  AND user_id = :user_id
                  AND new_value = :document_id
            """),
            {
                "case_id": case_id,
                "user_id": user_id,
                "document_id": str(document_id),
            },
        )

        assert audit_count == 1

    print("PASS: Persisted bytes verified")
    print("PASS: Document audit event verified")

    print(f"Document ID: {document_id}")
    print(f"Document size: {len(CONTENT)} bytes")
    print(f"SHA-256: {EXPECTED_HASH}")

    print("PASS: M4-03 PostgreSQL validation completed")
