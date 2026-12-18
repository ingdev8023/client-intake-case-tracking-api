
import secrets

from datetime import date
from getpass import getpass

from flask_migrate import upgrade, downgrade
from sqlalchemy import URL, inspect, text
from sqlalchemy.exc import IntegrityError

from app import create_app
from app.extensions.extensions import db
from app.models.models import Client, Case, User, Task


DATABASE = "client_intake_tasks_test"
ROLE = "client_perf_user"

BASE_REVISION = "a105c4e01b01"
TASKS_REVISION = "a108c4e02b01"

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


def verify_schema(upgraded):
    """Verify task constraints, indexes and revision."""

    inspector = inspect(db.engine)

    columns = {
        column["name"]: column
        for column in inspector.get_columns("tasks")
    }

    for name in ("created_at", "updated_at"):
        assert columns[name]["nullable"] == (not upgraded)

    checks = {
        constraint["name"]
        for constraint in inspector.get_check_constraints("tasks")
    }

    expected_checks = {
        "ck_tasks_status",
        "ck_tasks_priority",
    }

    indexes = {
        index["name"]: index["column_names"]
        for index in inspector.get_indexes("tasks")
    }

    expected_indexes = {
        "ix_tasks_case_created_id": [
            "case_id",
            "created_at",
            "task_id",
        ],
        "ix_tasks_assignee_created_id": [
            "assigned_to",
            "created_at",
            "task_id",
        ],
    }

    if upgraded:
        assert expected_checks.issubset(checks)

        for name, fields in expected_indexes.items():
            assert indexes[name] == fields

    else:
        assert expected_checks.isdisjoint(checks)

        for name in expected_indexes:
            assert name not in indexes

    expected_revision = (
        TASKS_REVISION if upgraded else BASE_REVISION
    )

    with db.engine.connect() as connection:
        revision = connection.scalar(
            text("SELECT version_num FROM alembic_version")
        )

    assert revision == expected_revision

    print(f"PASS: Schema verified at {revision}")


def read_task(task_id):
    """Read the complete persisted record independently."""

    with db.engine.connect() as connection:

        record = connection.execute(
            text("""
                SELECT *
                FROM tasks
                WHERE task_id = :task_id
            """),
            {"task_id": task_id},
        ).mappings().one()

        return dict(record)


def verify_task(task_id, original_record):
    """Verify that migration preserved the entire record."""

    assert read_task(task_id) == original_record

    print("PASS: Existing task preserved")


def expect_constraint_violation(
    statement,
    task_id,
    expected_code,
    expected_constraint=None,
):
    """Execute invalid SQL and verify its database error."""

    try:
        with db.engine.begin() as connection:

            connection.execute(
                text(statement),
                {"task_id": task_id},
            )

    except IntegrityError as exc:

        assert exc.orig.pgcode == expected_code

        if expected_constraint is not None:

            assert (
                exc.orig.diag.constraint_name
                == expected_constraint
            )

        print(
            f"PASS: Constraint violation rejected "
            f"({expected_code})"
        )

    else:
        raise AssertionError(
            "PostgreSQL accepted an invalid operation"
        )


with app.app_context():

    # Safety check before applying migrations.
    with db.engine.connect() as connection:

        identity = connection.execute(
            text("SELECT current_database(), current_user")
        ).one()

        if tuple(identity) != (DATABASE, ROLE):
            raise RuntimeError("Unsafe database connection")

    if inspect(db.engine).get_table_names():
        raise RuntimeError("Expected an empty test database")

    print("PASS: Isolated database verified")

    # 1. Apply initial schema and Notes migration.
    upgrade(revision=BASE_REVISION)

    verify_schema(upgraded=False)

    # 2. Create synthetic users.

    admin = User(
        user_name="Migration Admin",
        user_email="tasks-admin@example.com",
        user_role="admin",
        user_password=secrets.token_hex(32),
        is_active=True,
    )

    staff = User(
        user_name="Original Assignee",
        user_email="tasks-staff@example.com",
        user_role="staff",
        user_password=secrets.token_hex(32),
        is_active=True,
    )

    second_staff = User(
        user_name="New Assignee",
        user_email="tasks-staff2@example.com",
        user_role="staff",
        user_password=secrets.token_hex(32),
        is_active=True,
    )

    client = Client(
        client_first_name="Synthetic",
        client_lastname="Client",
        client_phone="555-0100",
        client_email="tasks-client@example.com",
        client_address="Test address",
        client_date_of_birth=date(1990, 1, 1),
    )

    db.session.add_all([
        admin,
        staff,
        second_staff,
        client,
    ])

    db.session.flush()

    case = Case(
        case_type="VAWA",
        case_status="open",
        case_stage="intake",
        client_id=client.client_id,
    )

    db.session.add(case)
    db.session.flush()

    # 3. Insert a valid task before the new migration.

    task = Task(
        task_title="Migration validation",
        task_description="Synthetic task record",
        task_priority="high",
        task_status="pending",
        due_date=date(2027, 1, 15),
        assigned_to=staff.user_id,
        created_by=admin.user_id,
        case_id=case.case_id,
    )

    db.session.add(task)
    db.session.flush()

    task_id = task.task_id

    db.session.commit()
    db.session.remove()

    original_record = read_task(task_id)

    print("PASS: Synthetic task created")

    # 4. Upgrade.
    upgrade(revision=TASKS_REVISION)

    verify_schema(upgraded=True)
    verify_task(task_id, original_record)

    # 5. Downgrade.
    downgrade(revision=BASE_REVISION)

    verify_schema(upgraded=False)
    verify_task(task_id, original_record)

    # 6. Reapply migration.
    upgrade(revision=TASKS_REVISION)

    verify_schema(upgraded=True)
    verify_task(task_id, original_record)

    # 7. Verify database-level status protection.
    expect_constraint_violation(
        """
        UPDATE tasks
        SET task_status = 'invalid'
        WHERE task_id = :task_id
        """,
        task_id,
        "23514",
        "ck_tasks_status",
    )

    # 8. Verify database-level priority protection.
    expect_constraint_violation(
        """
        UPDATE tasks
        SET task_priority = 'urgent'
        WHERE task_id = :task_id
        """,
        task_id,
        "23514",
        "ck_tasks_priority",
    )

    # 9. Verify mandatory timestamps.
    expect_constraint_violation(
        """
        UPDATE tasks
        SET created_at = NULL
        WHERE task_id = :task_id
        """,
        task_id,
        "23502",
    )

    expect_constraint_violation(
        """
        UPDATE tasks
        SET updated_at = NULL
        WHERE task_id = :task_id
        """,
        task_id,
        "23502",
    )

    # 10. Confirm rejected SQL changed nothing.
    verify_task(task_id, original_record)

    print("PASS: M4-02 migration lifecycle completed")
