
import secrets

from concurrent.futures import ThreadPoolExecutor
from getpass import getpass
from queue import Queue
from threading import Event
from time import monotonic, sleep

from sqlalchemy import URL, event, text

from app import create_app
from app.extensions.extensions import db
from app.models.models import Task
from app.services.tasks import (
    reassign_task,
    update_task_status,
)


DATABASE = "client_intake_tasks_test"
ROLE = "client_perf_user"
REVISION = "a108c4e02b01"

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


def configure_session(session):
    verify_connection(session)

    session.execute(
        text("SET LOCAL statement_timeout = '20s'")
    )

    session.execute(
        text("SET LOCAL lock_timeout = '15s'")
    )

    return session.execute(
        text("SELECT pg_backend_pid()")
    ).scalar_one()


def find_user_id(email):
    with db.engine.connect() as connection:
        return connection.execute(
            text("""
                SELECT user_id
                FROM "user"
                WHERE user_email = :email
            """),
            {"email": email},
        ).scalar_one()


def read_task(task_id):
    with db.engine.connect() as connection:
        return connection.execute(
            text("""
                SELECT *
                FROM tasks
                WHERE task_id = :task_id
            """),
            {"task_id": task_id},
        ).mappings().one()


def read_audit_events(case_id, action):
    with db.engine.connect() as connection:
        return [
            dict(row)
            for row in connection.execute(
                text("""
                    SELECT *
                    FROM audit_log
                    WHERE case_id = :case_id
                    AND action = :action
                    ORDER BY log_id
                """),
                {
                    "case_id": case_id,
                    "action": action,
                },
            ).mappings()
        ]


release_transaction = Event()
allow_commit = Event()

admin_ready = Queue()
staff_ready = Queue()


def administrator_transaction(
    case_id, task_id, admin_id, new_assignee
):
    with app.app_context():

        session = db.session()

        try:
            pid = configure_session(session)

            def pause_before_commit(current_session):
                admin_ready.put(pid)

                print(
                    "Transaction A: reassignment prepared"
                )

                if (
                    not release_transaction.wait(timeout=25)
                    or not allow_commit.is_set()
                ):
                    raise RuntimeError(
                        "Experiment aborted before commit"
                    )

            event.listen(
                session,
                "before_commit",
                pause_before_commit,
                once=True,
            )

            return reassign_task(
                case_id,
                task_id,
                {"assigned_to": new_assignee},
                admin_id,
            )

        finally:
            session.rollback()
            db.session.remove()


def staff_transaction(
    case_id, task_id, original_assignee
):
    with app.app_context():

        session = db.session()

        try:
            pid = configure_session(session)

            # Deliberately load the old ORM state.
            cached_task = session.get(Task, task_id)

            assert (
                cached_task.assigned_to
                == original_assignee
            )

            print(
                "Transaction B: old assignment loaded"
            )

            staff_ready.put(pid)

            # Keep cached_task referenced during the call.
            return update_task_status(
                case_id,
                task_id,
                {"task_status": "in_progress"},
                original_assignee,
            )

        finally:
            session.rollback()
            db.session.remove()


def verify_blocking(blocker_pid, waiting_pid):

    deadline = monotonic() + 5

    with db.engine.connect() as connection:

        while monotonic() < deadline:

            blockers = connection.execute(
                text("""
                    SELECT pg_blocking_pids(:pid)
                """),
                {"pid": waiting_pid},
            ).scalar_one()

            if blocker_pid in blockers:

                print("PASS: PostgreSQL confirmed blocking")
                print(f"Blocking PID: {blocker_pid}")
                print(f"Waiting PID: {waiting_pid}")

                return

            sleep(0.1)

    raise RuntimeError(
        "Expected blocking relationship was not observed"
    )


with app.app_context():

    # 1. Verify the isolated database.

    with db.engine.connect() as connection:

        verify_connection(connection)

        revision = connection.execute(
            text("SELECT version_num FROM alembic_version")
        ).scalar_one()

        if revision != REVISION:
            raise RuntimeError("Unexpected database revision")

        seed = connection.execute(
            text("""
                SELECT task_id, case_id
                FROM tasks
                WHERE task_title = :title
            """),
            {"title": "Migration validation"},
        ).mappings().one()

    print("PASS: Isolated database verified")

    task_id = seed["task_id"]
    case_id = seed["case_id"]

    admin_id = find_user_id(
        "tasks-admin@example.com"
    )

    original_assignee = find_user_id(
        "tasks-staff@example.com"
    )

    new_assignee = find_user_id(
        "tasks-staff2@example.com"
    )

    original_task = dict(read_task(task_id))

    if (
        original_task["task_status"] != "pending"
        or original_task["assigned_to"]
        != original_assignee
    ):
        raise RuntimeError("Unexpected initial task state")

    original_status_logs = read_audit_events(
        case_id, "case_task_status_changed"
    )

    original_assignment_logs = read_audit_events(
        case_id, "case_task_reassigned"
    )

    print("PASS: Initial task state verified")

    # 2. Execute both transactions concurrently.

    with ThreadPoolExecutor(max_workers=2) as executor:

        try:
            future_a = executor.submit(
                administrator_transaction,
                case_id,
                task_id,
                admin_id,
                new_assignee,
            )

            pid_a = admin_ready.get(timeout=8)

            future_b = executor.submit(
                staff_transaction,
                case_id,
                task_id,
                original_assignee,
            )

            pid_b = staff_ready.get(timeout=8)

            assert pid_a != pid_b

            # Observe real database contention.
            verify_blocking(pid_a, pid_b)

            # Only now permit the administrator to commit.
            allow_commit.set()

        finally:
            release_transaction.set()

        response_a, status_a = future_a.result(timeout=25)
        response_b, status_b = future_b.result(timeout=25)

    # 3. Verify service responses.

    assert status_a == 200, (response_a, status_a)
    assert status_b == 403, (response_b, status_b)

    assert response_a["assigned_to"] == new_assignee

    print("PASS: Administrator reassignment committed")
    print("PASS: Original assignee rejected with 403")

    # 4. Independently inspect persistent state.

    final_task = read_task(task_id)

    assert final_task["assigned_to"] == new_assignee
    assert final_task["task_status"] == "pending"

    assert (
        final_task["created_by"]
        == original_task["created_by"]
    )

    print("PASS: New assignment preserved")
    print("PASS: Task status unchanged")
    print("PASS: Original authorship preserved")

    # 5. Verify transactional audit history.

    final_assignment_logs = read_audit_events(
        case_id, "case_task_reassigned"
    )

    final_status_logs = read_audit_events(
        case_id, "case_task_status_changed"
    )

    assert len(final_assignment_logs) == (
        len(original_assignment_logs) + 1
    )

    assert (
        final_assignment_logs[:-1]
        == original_assignment_logs
    )

    assignment_log = final_assignment_logs[-1]

    assert assignment_log["user_id"] == admin_id

    assert assignment_log["old_value"] == (
        f"task:{task_id}:assignee:{original_assignee}"
    )

    assert assignment_log["new_value"] == (
        f"task:{task_id}:assignee:{new_assignee}"
    )

    assert final_status_logs == original_status_logs

    print("PASS: Exactly one reassignment audit event")
    print("PASS: No unauthorized status audit event")

    print("PASS: M4-02 concurrency validation completed")
