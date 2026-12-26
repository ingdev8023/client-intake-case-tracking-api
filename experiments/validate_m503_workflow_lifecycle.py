import secrets

from concurrent.futures import ThreadPoolExecutor
from getpass import getpass
from queue import Queue
from threading import Event
from time import monotonic, sleep

from flask_migrate import upgrade, downgrade
from sqlalchemy import URL, inspect, text
from sqlalchemy.exc import IntegrityError

from app import create_app
from app.extensions.extensions import db

from app.models.models import (
    Workflow,
    WorkflowVersion,
    WorkflowStage,
)

from app.services.workflow_lifecycle import (
    WorkflowLifecycleError,
    lock_workflow_version,
    publish_workflow_version,
    retire_workflow_version,
)

from app.services.workflow_configuration import (
    add_workflow_stage,
    add_workflow_transition,
)

from app.services.workflow_validation import (
    WorkflowValidationError,
)


DATABASE = "client_intake_workflow_lifecycle_test"
ROLE = "client_perf_user"

BASE_REVISION = "a122c4e05b01"
TARGET_REVISION = "a125c4e05c01"


def build_app():

    database_url = URL.create(
        "postgresql+psycopg2",
        username=ROLE,
        password=getpass("PostgreSQL test role password: "),
        host="127.0.0.1",
        port=5432,
        database=DATABASE,
    )

    return create_app({
        "SQLALCHEMY_DATABASE_URI": database_url,
        "JWT_SECRET_KEY": secrets.token_hex(32),
        "TESTING": True,
    })


def verify_database():

    with db.engine.connect() as connection:

        identity = connection.execute(
            text("SELECT current_database(), current_user")
        ).one()

        if tuple(identity) != (DATABASE, ROLE):

            raise RuntimeError(
                "Unsafe database connection"
            )

        isolation = connection.scalar(
            text("SHOW transaction_isolation")
        )

        assert isolation == "read committed"

    if inspect(db.engine).get_table_names(schema="public"):

        raise RuntimeError(
            "Expected an empty test database"
        )

    print("PASS: Isolated database verified")
    print("PASS: READ COMMITTED isolation verified")
def current_revision():

    with db.engine.connect() as connection:

        return connection.scalar(
            text("SELECT version_num FROM alembic_version")
        )


def seed_previous_schema():

    workflow = Workflow(
        workflow_key="synthetic_operations",
        workflow_name="Synthetic operations",
    )

    db.session.add(workflow)
    db.session.flush()

    version_ids = []

    for number in [1, 2]:

        version = WorkflowVersion(
            workflow_id=workflow.workflow_id,
            version_number=number,
        )

        db.session.add(version)
        db.session.flush()

        version_id = version.workflow_version_id

        version_ids.append(version_id)

        stage_ids = []

        for key in ["intake", "review", "completed"]:

            stage_id = db.session.execute(
                text("""
                    INSERT INTO workflow_stages (
                        workflow_version_id,
                        stage_key,
                        stage_name
                    )
                    VALUES (:version, :key, :name)
                    RETURNING stage_id
                """),
                {
                    "version": version_id,
                    "key": key,
                    "name": key.title(),
                },
            ).scalar_one()

            stage_ids.append(stage_id)

        for source, target in zip(
            stage_ids,
            stage_ids[1:],
        ):

            db.session.execute(
                text("""
                    INSERT INTO workflow_transitions (
                        workflow_version_id,
                        from_stage_id,
                        to_stage_id
                    )
                    VALUES (:version, :source, :target)
                """),
                {
                    "version": version_id,
                    "source": source,
                    "target": target,
                },
            )

    db.session.commit()
    db.session.remove()

    return version_ids
def snapshot_graphs():

    queries = [
        "SELECT * FROM workflows ORDER BY workflow_id",
        """
        SELECT *
        FROM workflow_versions
        ORDER BY workflow_version_id
        """,
        """
        SELECT stage_id, workflow_version_id,
               stage_key, stage_name
        FROM workflow_stages
        ORDER BY stage_id
        """,
        """
        SELECT *
        FROM workflow_transitions
        ORDER BY transition_id
        """,
    ]

    with db.engine.connect() as connection:

        return [
            [
                tuple(row)
                for row in connection.execute(text(query))
            ]
            for query in queries
        ]


def verify_markers(expected):

    columns = {
        column["name"]: column
        for column in inspect(db.engine).get_columns(
            "workflow_stages"
        )
    }

    for name in ["is_initial", "is_terminal"]:

        assert (name in columns) == expected

        if expected:

            assert columns[name]["nullable"] is False


def validate_migration():

    upgrade(revision=BASE_REVISION)

    assert current_revision() == BASE_REVISION

    version_ids = seed_previous_schema()

    with db.engine.connect() as connection:

        non_drafts = connection.scalar(
            text("""
                SELECT COUNT(*)
                FROM workflow_versions
                WHERE status != 'draft'
            """)
        )

        assert non_drafts == 0

    original_data = snapshot_graphs()

    upgrade(revision=TARGET_REVISION)

    assert current_revision() == TARGET_REVISION

    verify_markers(expected=True)

    assert snapshot_graphs() == original_data

    print("PASS: Upgrade preserved existing graphs")

    downgrade(revision=BASE_REVISION)

    assert current_revision() == BASE_REVISION

    verify_markers(expected=False)

    assert snapshot_graphs() == original_data

    print("PASS: Downgrade preserved existing graphs")

    upgrade(revision=TARGET_REVISION)

    assert current_revision() == TARGET_REVISION

    verify_markers(expected=True)

    assert snapshot_graphs() == original_data

    print("PASS: Re-upgrade preserved existing graphs")

    with db.engine.connect() as connection:

        markers = connection.execute(
            text("""
                SELECT is_initial, is_terminal
                FROM workflow_stages
            """)
        ).all()

        assert len(markers) == 6

        assert all(
            tuple(row) == (False, False)
            for row in markers
        )

    print("PASS: Existing stage markers initialized")

    return version_ids
def validate_marker_constraints(version_id):

    with db.engine.connect() as connection:

        transaction = connection.begin()

        try:

            markers = connection.execute(
                text("""
                    INSERT INTO workflow_stages (
                        workflow_version_id,
                        stage_key,
                        stage_name
                    )
                    VALUES (
                        :version,
                        'default_test',
                        'Default test'
                    )
                    RETURNING is_initial, is_terminal
                """),
                {"version": version_id},
            ).one()

            assert tuple(markers) == (False, False)

        finally:

            transaction.rollback()

    print("PASS: Server-side Boolean defaults verified")

    try:

        with db.engine.begin() as connection:

            connection.execute(
                text("""
                    UPDATE workflow_stages
                    SET is_initial = TRUE,
                        is_terminal = TRUE
                    WHERE workflow_version_id = :version
                      AND stage_key = 'review'
                """),
                {"version": version_id},
            )

    except IntegrityError as exc:

        assert exc.orig.pgcode == "23514"

        assert exc.orig.diag.constraint_name == (
            "ck_workflow_stages_distinct_markers"
        )

    else:

        raise AssertionError(
            "Expected marker CHECK violation"
        )

    print("PASS: Distinct marker constraint enforced")


def configure_valid_graphs():

    with db.engine.begin() as connection:

        connection.execute(
            text("""
                UPDATE workflow_stages
                SET is_initial = (stage_key = 'intake'),
                    is_terminal = (stage_key = 'completed')
            """)
        )

    print("PASS: Synthetic graphs configured")
def run_operation(version_id, operation):

    if operation == "publish":

        return publish_workflow_version(version_id)

    if operation == "configure":

        return add_workflow_stage(
            version_id,
            stage_key="disconnected_qa",
            stage_name="Disconnected QA",
        )

    raise ValueError("Unknown experiment operation")


def prepare_transaction():

    db.session.execute(
        text("SET LOCAL lock_timeout = '20s'")
    )

    db.session.execute(
        text("SET LOCAL statement_timeout = '25s'")
    )

    return db.session.execute(
        text("SELECT pg_backend_pid()")
    ).scalar_one()
def winning_worker(
    app,
    version_id,
    operation,
    ready,
    release,
):

    with app.app_context():

        try:

            pid = prepare_transaction()

            lock_workflow_version(version_id)

            ready.put(pid)

            if not release.wait(timeout=15):

                raise TimeoutError(
                    "Experiment release signal not received"
                )

            result = run_operation(
                version_id,
                operation,
            )

            assert not db.session().in_transaction()

            return result

        finally:

            db.session.remove()

def waiting_worker(
    app,
    version_id,
    operation,
    ready,
):

    with app.app_context():

        try:

            pid = prepare_transaction()

            cached_version = db.session.get(
                WorkflowVersion,
                version_id,
            )

            assert cached_version.status == "draft"

            ready.put(pid)

            try:

                result = run_operation(
                    version_id,
                    operation,
                )

            except (
                WorkflowLifecycleError,
                WorkflowValidationError,
            ) as exc:

                assert not db.session().in_transaction()

                return exc.code

            else:

                raise AssertionError(
                    f"Expected rejection, got {result}"
                )

        finally:

            db.session.remove()
def verify_blocking(holder_pid, waiter_pid):

    deadline = monotonic() + 5

    with db.engine.connect() as connection:

        while monotonic() < deadline:

            blocked = connection.scalar(
                text("""
                    SELECT :holder = ANY(
                        pg_blocking_pids(:waiter)
                    )
                """),
                {
                    "holder": holder_pid,
                    "waiter": waiter_pid,
                },
            )

            if blocked:

                print(
                    f"PASS: PID {waiter_pid} "
                    f"blocked by PID {holder_pid}"
                )

                return

            sleep(0.05)

    raise AssertionError(
        "Expected PostgreSQL lock contention "
        "was not observed"
    )
def run_race(
    app,
    version_id,
    winner,
    waiter,
    expected_error,
):

    winner_ready = Queue()
    waiter_ready = Queue()

    release = Event()

    with ThreadPoolExecutor(max_workers=2) as executor:

        first = executor.submit(
            winning_worker,
            app,
            version_id,
            winner,
            winner_ready,
            release,
        )

        try:

            holder_pid = winner_ready.get(timeout=5)

            second = executor.submit(
                waiting_worker,
                app,
                version_id,
                waiter,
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

        winning_result = first.result(timeout=30)

        waiting_result = second.result(timeout=30)

        assert waiting_result == expected_error

    print(
        f"PASS: {winner} wins; "
        f"{waiter} rejected with {expected_error}"
    )

    return winning_result
def verify_final_state(
    version_id,
    expected_status,
    expected_stage_count,
):

    with db.engine.connect() as connection:

        status = connection.scalar(
            text("""
                SELECT status
                FROM workflow_versions
                WHERE workflow_version_id = :version
            """),
            {"version": version_id},
        )

        stage_count = connection.scalar(
            text("""
                SELECT COUNT(*)
                FROM workflow_stages
                WHERE workflow_version_id = :version
            """),
            {"version": version_id},
        )

        transition_count = connection.scalar(
            text("""
                SELECT COUNT(*)
                FROM workflow_transitions
                WHERE workflow_version_id = :version
            """),
            {"version": version_id},
        )

    assert status == expected_status
    assert stage_count == expected_stage_count
    assert transition_count == 2

    print(
        f"PASS: Version {version_id}: "
        f"{status}, {stage_count} stages, "
        f"{transition_count} transitions"
    )
def verify_non_draft_protection(version_id):

    stages = db.session.scalars(
        db.select(WorkflowStage).where(
            WorkflowStage.workflow_version_id
            == version_id
        )
    ).all()

    stage_ids = {
        stage.stage_key: stage.stage_id
        for stage in stages
    }

    db.session.remove()

    for status in ["published", "retired"]:

        if status == "retired":

            result = retire_workflow_version(version_id)

            assert result["status"] == "retired"

        for operation in [
            lambda: add_workflow_stage(
                version_id,
                stage_key="forbidden",
                stage_name="Forbidden stage",
            ),
            lambda: add_workflow_transition(
                version_id,
                from_stage_id=stage_ids["intake"],
                to_stage_id=stage_ids["completed"],
            ),
        ]:

            try:

                operation()

            except WorkflowLifecycleError as exc:

                assert exc.code == (
                    "workflow_version_not_editable"
                )

                assert not db.session().in_transaction()

            else:

                raise AssertionError(
                    "Non-draft graph was modified"
                )

        verify_final_state(version_id, status, 3)

        print(
            f"PASS: {status} configuration protected"
        )
def main():

    app = build_app()

    with app.app_context():

        verify_database()

        first, second = validate_migration()

        validate_marker_constraints(first)

        configure_valid_graphs()

        # Scenario A: publication wins.

        result = run_race(
            app=app,
            version_id=first,
            winner="publish",
            waiter="configure",
            expected_error=(
                "workflow_version_not_editable"
            ),
        )

        assert result["status"] == "published"

        verify_final_state(first, "published", 3)

        # Scenario B: configuration wins.

        result = run_race(
            app=app,
            version_id=second,
            winner="configure",
            waiter="publish",
            expected_error="unreachable_stage",
        )

        assert result["stage_key"] == "disconnected_qa"

        verify_final_state(second, "draft", 4)

        verify_non_draft_protection(first)

        assert current_revision() == TARGET_REVISION

        print(
            "PASS: M5-03 PostgreSQL validation completed"
        )


if __name__ == "__main__":

    main()
