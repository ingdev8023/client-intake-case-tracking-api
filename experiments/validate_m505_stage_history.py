import secrets

from getpass import getpass
from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from threading import Event

from sqlalchemy import URL, inspect, select, text
from sqlalchemy.exc import IntegrityError

from app import create_app
from app.extensions.extensions import db
from app.models.models import Case

from app.services.cases import (
    add_case,
    transition_case_stage,
)

from experiments.validate_m504_case_workflows import (
    migrate_up,
    migrate_down,
    seed_previous_schema,
    snapshot,
    case_links,
    execute,
)

from experiments.validate_m503_workflow_lifecycle import (
    current_revision,
    prepare_transaction,
    verify_blocking,
)


DATABASE = "client_intake_stage_history_test"
ROLE = "client_perf_user"

SEED_REVISION = "a125c4e05c01"
BASE = "a127c4e05d01"
TARGET = "a128c4e05e01"


def build_app():

    url = URL.create(
        "postgresql+psycopg2",
        username=ROLE,
        password=getpass("PostgreSQL test role password: "),
        host="127.0.0.1",
        port=5432,
        database=DATABASE,
    )

    return create_app({
        "SQLALCHEMY_DATABASE_URI": url,
        "JWT_SECRET_KEY": secrets.token_hex(32),
        "TESTING": True,
    })


def verify_database():

    with db.engine.connect() as conn:

        identity = conn.execute(
            text("SELECT current_database(), current_user")
        ).one()

        if tuple(identity) != (DATABASE, ROLE):

            raise RuntimeError("Unsafe database connection")

        assert conn.scalar(
            text("SHOW transaction_isolation")
        ) == "read committed"

    if inspect(db.engine).get_table_names(schema="public"):

        raise RuntimeError("Expected an empty test database")

    print("PASS: Isolated PostgreSQL database verified")
def history_rows():

    with db.engine.connect() as conn:

        return execute(
            conn,
            """
            SELECT history_id, case_id,
                   workflow_version_id,
                   from_stage_id, to_stage_id,
                   changed_by, changed_at
            FROM case_stage_history
            ORDER BY history_id
            """,
        ).all()


def validate_migration():

    migrate_up(SEED_REVISION)

    data = seed_previous_schema()

    migrate_up(BASE)

    original = snapshot()
    original_links = case_links()

    migrate_up(TARGET)

    assert current_revision() == TARGET

    assert snapshot() == original
    assert case_links() == original_links
    assert history_rows() == []

    inspector = inspect(db.engine)

    constraints = {
        item["name"]
        for item in inspector.get_unique_constraints("cases")
    }

    assert "uq_cases_id_workflow_version" in constraints

    print("PASS: History migration applied")
    print("PASS: Existing operational records preserved")
    print("PASS: No fabricated historical events")

    migrate_down(BASE)

    assert current_revision() == BASE

    assert not inspect(db.engine).has_table(
        "case_stage_history"
    )

    assert snapshot() == original
    assert case_links() == original_links

    migrate_up(TARGET)

    assert current_revision() == TARGET
    assert snapshot() == original
    assert case_links() == original_links
    assert history_rows() == []

    print("PASS: Empty-table downgrade and re-upgrade")

    return data
def validate_initialization(data):

    version_id = data["custom_version"]
    initial_stage_id = data["custom_stage"]

    result, status = add_case(
        {
            "case_type": "Software project",
            "case_status": "open",
            "workflow_version_id": version_id,
            "client_id": data["client_id"],
            "assigned_user_ids": [
                data["recipient_id"]
            ],
        },
        data["actor_id"],
    )

    assert status == 201

    case_id = result["case_id"]

    records = history_rows()

    assert len(records) == 1

    initial = records[0]

    assert initial.case_id == case_id
    assert initial.workflow_version_id == version_id
    assert initial.from_stage_id is None
    assert initial.to_stage_id == initial_stage_id
    assert initial.changed_by == data["actor_id"]
    assert initial.changed_at is not None

    with db.engine.connect() as conn:

        target_id = execute(
            conn,
            """
            SELECT stage_id
            FROM workflow_stages
            WHERE workflow_version_id = :version
              AND is_terminal IS TRUE
            """,
            version=version_id,
        ).scalar_one()

        other_stage_id = execute(
            conn,
            """
            SELECT stage_id
            FROM workflow_stages
            WHERE workflow_version_id != :version
            LIMIT 1
            """,
            version=version_id,
        ).scalar_one()

    db.session.remove()

    print("PASS: Genuine initialization event persisted")

    return {
        "case_id": case_id,
        "user_id": data["actor_id"],
        "expected_stage_id": initial_stage_id,
        "expected_history_id": initial.history_id,
        "to_stage_id": target_id,
        "version_id": version_id,
        "other_stage_id": other_stage_id,
    }


def validate_constraints(data):

    before = history_rows()

    scenarios = [
        (
            None,
            data["expected_stage_id"],
            "23505",
            "uq_case_stage_history_initialization",
        ),
        (
            data["expected_stage_id"],
            data["other_stage_id"],
            "23503",
            "fk_case_stage_history_target",
        ),
    ]

    for source, target, sqlstate, constraint in scenarios:

        try:

            with db.engine.begin() as conn:

                execute(
                    conn,
                    """
                    INSERT INTO case_stage_history (
                        case_id,
                        workflow_version_id,
                        from_stage_id,
                        to_stage_id,
                        changed_by,
                        changed_at
                    )
                    VALUES (
                        :case_id,
                        :version_id,
                        :source,
                        :target,
                        :actor,
                        CURRENT_TIMESTAMP AT TIME ZONE 'UTC'
                    )
                    """,
                    case_id=data["case_id"],
                    version_id=data["version_id"],
                    source=source,
                    target=target,
                    actor=data["user_id"],
                )

        except IntegrityError as exc:

            assert exc.orig.pgcode == sqlstate

            assert exc.orig.diag.constraint_name == (
                constraint
            )

        else:

            raise AssertionError(
                "Expected constraint violation"
            )

        assert history_rows() == before

        print(f"PASS: PostgreSQL enforced {constraint}")
def movement_worker(app, data, ready, release=None):

    with app.app_context():

        try:

            pid = prepare_transaction()

            if release is not None:

                db.session.scalar(
                    select(Case)
                    .where(
                        Case.case_id == data["case_id"]
                    )
                    .with_for_update()
                )

            ready.put(pid)

            if release is not None:

                if not release.wait(timeout=15):

                    raise TimeoutError(
                        "Movement release timeout"
                    )

            result = transition_case_stage(
                case_id=data["case_id"],
                user_id=data["user_id"],
                expected_stage_id=data["expected_stage_id"],
                expected_history_id=data["expected_history_id"],
                to_stage_id=data["to_stage_id"],
            )

            assert not db.session().in_transaction()

            return result

        finally:

            db.session.remove()


def validate_concurrency(app, data):

    winner_ready = Queue()
    waiter_ready = Queue()

    release = Event()

    with ThreadPoolExecutor(max_workers=2) as executor:

        first = executor.submit(
            movement_worker,
            app,
            data,
            winner_ready,
            release,
        )

        try:

            holder_pid = winner_ready.get(timeout=5)

            second = executor.submit(
                movement_worker,
                app,
                data,
                waiter_ready,
            )

            waiter_pid = waiter_ready.get(timeout=5)

            assert holder_pid != waiter_pid

            verify_blocking(
                holder_pid,
                waiter_pid,
            )

        finally:

            release.set()

        winner, winner_status = first.result(timeout=30)

        rejected, rejected_status = second.result(timeout=30)

    assert winner_status == 200

    assert rejected_status == 409

    assert rejected["error"] == "stale_case_stage"

    records = history_rows()

    assert len(records) == 2

    latest = records[-1]

    assert latest.history_id == winner["latest_history_id"]
    assert latest.case_id == data["case_id"]
    assert latest.from_stage_id == data["expected_stage_id"]
    assert latest.to_stage_id == data["to_stage_id"]
    assert latest.changed_by == data["user_id"]

    with db.engine.connect() as conn:

        persisted = execute(
            conn,
            """
            SELECT current_stage_id, case_stage,
                   workflow_version_id, updated_by
            FROM cases
            WHERE case_id = :id
            """,
            id=data["case_id"],
        ).one()

        assert tuple(persisted) == (
            data["to_stage_id"],
            "delivered",
            data["version_id"],
            data["user_id"],
        )

        audit = execute(
            conn,
            """
            SELECT action, old_value,
                   new_value, user_id
            FROM audit_log
            WHERE case_id = :id
            """,
            id=data["case_id"],
        ).one()

        assert tuple(audit) == (
            "case_stage_changed",
            "discovery",
            "delivered",
            data["user_id"],
        )

    print("PASS: Concurrent stale movement rejected")
    print("PASS: Exactly one movement committed")
    print("PASS: Case, history and audit synchronized")
def validate_downgrade_guard():

    before = history_rows()
    original = snapshot()
    original_links = case_links()

    try:

        migrate_down(BASE)

    except RuntimeError as exc:

        assert "case stage history contains" in str(exc)

    else:

        raise AssertionError(
            "Populated history downgrade unexpectedly succeeded"
        )

    assert current_revision() == TARGET
    assert history_rows() == before
    assert snapshot() == original
    assert case_links() == original_links

    print("PASS: Populated history downgrade rejected")
    print("PASS: Operational history preserved")


def main():

    if not __debug__:

        raise RuntimeError(
            "Validation requires Python assertions"
        )

    app = build_app()

    with app.app_context():

        verify_database()

        data = validate_migration()

        movement = validate_initialization(data)

        validate_constraints(movement)

        validate_concurrency(app, movement)

        validate_downgrade_guard()

        assert current_revision() == TARGET

        print("PASS: M5-05 PostgreSQL validation completed")


if __name__ == "__main__":

    main()
