
import secrets

from concurrent.futures import ThreadPoolExecutor
from datetime import date
from getpass import getpass
from queue import Queue
from threading import Event
from time import monotonic, sleep

from flask_jwt_extended import create_access_token
from flask_migrate import upgrade, downgrade
from sqlalchemy import URL, inspect, text, event

from app import create_app
from app.extensions.extensions import db
from app.models.models import Client, Case, User
from app.services.cases import edit_case_users


DATABASE = "client_intake_notifications_test"
ROLE = "client_perf_user"

BASE_REVISION = "a111c4e03b01"
TARGET_REVISION = "a118c4e04b01"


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


def verify_connection(connection):

    identity = connection.execute(
        text("SELECT current_database(), current_user")
    ).one()

    if tuple(identity) != (DATABASE, ROLE):
        raise RuntimeError("Unsafe database connection")

    isolation = connection.execute(
        text("SHOW transaction_isolation")
    ).scalar_one()

    if isolation != "read committed":
        raise RuntimeError("Unexpected isolation level")


def validate_migration():

    with db.engine.connect() as connection:
        verify_connection(connection)

    if inspect(db.engine).get_table_names():
        raise RuntimeError("Expected an empty test database")

    print("PASS: Isolated database verified")

    upgrade(revision=BASE_REVISION)

    assert not inspect(db.engine).has_table(
        "notifications"
    )

    upgrade(revision=TARGET_REVISION)

    assert inspect(db.engine).has_table(
        "notifications"
    )

    print("PASS: Notifications migration applied")

    downgrade(revision=BASE_REVISION)

    assert not inspect(db.engine).has_table(
        "notifications"
    )

    print("PASS: Notifications downgrade completed")

    upgrade(revision=TARGET_REVISION)

    inspector = inspect(db.engine)

    columns = {
        column["name"]: column
        for column in inspector.get_columns(
            "notifications"
        )
    }

    assert len(columns) == 8

    assert {
        name
        for name, column in columns.items()
        if column["nullable"]
    } == {"task_id", "read_at"}

    assert len(
        inspector.get_foreign_keys("notifications")
    ) == 4

    indexes = {
        index["name"]: index["column_names"]
        for index in inspector.get_indexes(
            "notifications"
        )
    }

    assert indexes[
        "ix_notifications_recipient_created_id"
    ] == [
        "recipient_id",
        "created_at",
        "notification_id",
    ]

    assert indexes[
        "ix_notifications_recipient_read"
    ] == ["recipient_id", "read_at"]

    checks = {
        constraint["name"]
        for constraint in inspector.get_check_constraints(
            "notifications"
        )
    }

    assert "ck_notifications_event_reference" in checks

    with db.engine.connect() as connection:

        revision = connection.scalar(
            text("SELECT version_num FROM alembic_version")
        )

        assert revision == TARGET_REVISION

    print("PASS: PostgreSQL schema verified")


def seed_records():

    users = [
        User(
            user_name=name,
            user_email=email,
            user_role=role,
            user_password=secrets.token_hex(32),
            is_active=True,
        )
        for name, email, role in [
            ("Admin", "notification-admin@example.com", "admin"),
            ("Staff A", "notification-a@example.com", "staff"),
            ("Staff B", "notification-b@example.com", "staff"),
        ]
    ]

    customer = Client(
        client_first_name="Synthetic",
        client_lastname="Customer",
        client_phone="555-0100",
        client_email="notification-client@example.com",
        client_address="Test address",
        client_date_of_birth=date(1990, 1, 1),
    )

    db.session.add_all([*users, customer])
    db.session.flush()

    ids = (
        users[0].user_id,
        users[1].user_id,
        users[2].user_id,
        customer.client_id,
    )

    db.session.commit()
    db.session.remove()

    return ids


def auth_headers(user_id):

    token = create_access_token(
        identity=str(user_id)
    )

    return {
        "Authorization": f"Bearer {token}"
    }


def validate_concurrent_assignment(
    case_id, admin_id, recipient_id
):

    release = Event()
    allow_commit = Event()

    ready_a = Queue()
    ready_b = Queue()

    payload = {
        "action": "add",
        "user_assigned_ids": [recipient_id],
    }

    def transaction_a():

        with app.app_context():

            session = db.session()

            try:

                verify_connection(session)

                session.execute(
                    text("SET LOCAL statement_timeout = '20s'")
                )

                pid = session.scalar(
                    text("SELECT pg_backend_pid()")
                )

                def pause_before_commit(current_session):

                    ready_a.put(pid)

                    if (
                        not release.wait(timeout=25)
                        or not allow_commit.is_set()
                    ):
                        raise RuntimeError(
                            "Concurrency experiment aborted"
                        )

                event.listen(
                    session,
                    "before_commit",
                    pause_before_commit,
                    once=True,
                )

                return edit_case_users(
                    payload, case_id, admin_id
                )

            finally:
                session.rollback()
                db.session.remove()

    def transaction_b():

        with app.app_context():

            session = db.session()

            try:

                verify_connection(session)

                session.execute(
                    text("SET LOCAL statement_timeout = '20s'")
                )

                session.execute(
                    text("SET LOCAL lock_timeout = '15s'")
                )

                pid = session.scalar(
                    text("SELECT pg_backend_pid()")
                )

                cached_case = session.get(Case, case_id)

                cached_members = {
                    user.user_id
                    for user in cached_case.assigned_users
                }

                assert recipient_id not in cached_members

                print("PASS: Stale relationship loaded")

                ready_b.put(pid)

                return edit_case_users(
                    payload, case_id, admin_id
                )

            finally:
                session.rollback()
                db.session.remove()

    with ThreadPoolExecutor(max_workers=2) as executor:

        try:

            future_a = executor.submit(transaction_a)

            pid_a = ready_a.get(timeout=8)

            future_b = executor.submit(transaction_b)

            pid_b = ready_b.get(timeout=8)

            assert pid_a != pid_b

            deadline = monotonic() + 5
            blocked = False

            with db.engine.connect() as connection:

                while monotonic() < deadline:

                    blockers = connection.scalar(
                        text("SELECT pg_blocking_pids(:pid)"),
                        {"pid": pid_b},
                    )

                    if pid_a in blockers:

                        blocked = True
                        break

                    sleep(0.1)

            assert blocked, "Expected blocking not observed"

            print("PASS: PostgreSQL confirmed blocking")
            print(f"Blocking PID: {pid_a}")
            print(f"Waiting PID: {pid_b}")

            allow_commit.set()

        finally:
            release.set()

        result_a, status_a = future_a.result(timeout=25)
        result_b, status_b = future_b.result(timeout=25)

    assert status_a == 200, result_a
    assert status_b == 400, result_b

    with db.engine.connect() as connection:

        memberships = connection.scalar(
            text("""
                SELECT COUNT(*)
                FROM users_cases
                WHERE case_id = :case_id
                  AND user_id = :recipient
            """),
            {
                "case_id": case_id,
                "recipient": recipient_id,
            },
        )

        notifications = connection.scalar(
            text("""
                SELECT COUNT(*)
                FROM notifications
                WHERE case_id = :case_id
                  AND recipient_id = :recipient
                  AND event_type = 'case_assigned'
            """),
            {
                "case_id": case_id,
                "recipient": recipient_id,
            },
        )

        audit_events = connection.scalar(
            text("""
                SELECT COUNT(*)
                FROM audit_log
                WHERE case_id = :case_id
                  AND action = 'case_assigned_users_changed'
            """),
            {"case_id": case_id},
        )

    assert memberships == 1
    assert notifications == 1
    assert audit_events == 1

    print("PASS: Exactly one membership")
    print("PASS: Exactly one assignment notification")
    print("PASS: Exactly one assignment audit event")



def validate_business_operations():

    admin_id, staff_a, staff_b, customer_id = (
        seed_records()
    )

    admin_headers = auth_headers(admin_id)
    staff_headers = auth_headers(staff_a)
    second_headers = auth_headers(staff_b)

    client = app.test_client()

    response = client.post(
        "/cases",
        headers=admin_headers,
        json={
            "case_type": "VAWA",
            "case_status": "open",
            "case_stage": "intake",
            "client_id": customer_id,
            "assigned_user_ids": [staff_a],
        },
    )

    assert response.status_code == 201, response.get_json()

    case_id = response.get_json()["case_id"]

    db.session.remove()

    print("PASS: Case created in PostgreSQL")

    validate_concurrent_assignment(
        case_id, admin_id, staff_b
    )

    response = client.post(
        f"/cases/{case_id}/tasks",
        headers=admin_headers,
        json={
            "task_title": "Collect documents",
            "task_description": "Notification validation",
            "task_priority": "normal",
            "assigned_to": staff_a,
        },
    )

    assert response.status_code == 201

    task_id = response.get_json()["task_id"]

    print("PASS: Task assignment completed")

    response = client.patch(
        f"/cases/{case_id}/tasks/{task_id}/assignment",
        headers=admin_headers,
        json={"assigned_to": staff_b},
    )

    assert response.status_code == 200

    print("PASS: Task reassignment completed")

    response = client.get(
        "/notifications",
        headers=staff_headers,
    )

    assert response.status_code == 200

    items = response.get_json()["items"]

    assert len(items) == 2

    assert {
        item["event_type"] for item in items
    } == {"case_assigned", "task_assigned"}

    assert all(
        item["recipient_id"] == staff_a
        for item in items
    )

    response = client.get(
        "/notifications",
        headers=second_headers,
    )

    assert response.status_code == 200

    second_items = response.get_json()["items"]

    assert len(second_items) == 2

    assert {
        item["event_type"] for item in second_items
    } == {"case_assigned", "task_reassigned"}

    print("PASS: All notification event types verified")

    notification_id = items[0]["notification_id"]

    path = f"/notifications/{notification_id}/read"

    response = client.patch(
        path,
        headers=second_headers,
    )

    assert response.status_code == 404

    print("PASS: Recipient isolation verified")

    response = client.get(
        "/notifications/unread-count",
        headers=staff_headers,
    )

    assert response.status_code == 200
    assert response.get_json()["unread_count"] == 2

    first = client.patch(
        path,
        headers=staff_headers,
    )

    second = client.patch(
        path,
        headers=staff_headers,
    )

    assert first.status_code == 200
    assert second.status_code == 200

    assert first.get_json()["is_read"] is True
    assert first.get_json()["read_at"] is not None

    assert (
        first.get_json()["read_at"]
        == second.get_json()["read_at"]
    )

    print("PASS: Idempotent read operation verified")

    response = client.get(
        "/notifications/unread-count",
        headers=staff_headers,
    )

    assert response.status_code == 200
    assert response.get_json()["unread_count"] == 1

    print("PASS: Unread count verified")

    db.session.remove()

    with db.engine.connect() as connection:

        count = connection.scalar(
            text("SELECT COUNT(*) FROM notifications")
        )

        read_count = connection.scalar(
            text("""
                SELECT COUNT(*)
                FROM notifications
                WHERE read_at IS NOT NULL
            """)
        )

    assert count == 4
    assert read_count == 1

    print("PASS: Persistent notification state verified")


if __name__ == "__main__":

    with app.app_context():

        validate_migration()
        validate_business_operations()

        print("PASS: M4-04 PostgreSQL validation completed")
