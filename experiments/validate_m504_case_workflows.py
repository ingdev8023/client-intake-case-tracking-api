import secrets
from hashlib import sha256
from getpass import getpass
from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from threading import Event

from alembic import command
from alembic.config import Config

from sqlalchemy import URL, event, inspect, text
from sqlalchemy.exc import IntegrityError

from app import create_app
from app.extensions.extensions import db
from app.models.models import WorkflowVersion

from app.services.cases import add_case

from app.services.workflow_lifecycle import (
    lock_workflow_version,
    retire_workflow_version,
)

from app.services.workflow_validation import (
    validate_workflow_graph,
)

from experiments.validate_m503_workflow_lifecycle import (
    current_revision,
    prepare_transaction,
    verify_blocking,
)


DATABASE = "client_intake_case_workflow_test"
ROLE = "client_perf_user"

BASE = "a125c4e05c01"
TARGET = "a127c4e05d01"

LEGACY_KEY = "legacy_case_workflow"

STAGES = (
    "intake",
    "document_collection",
    "review",
    "edits",
    "pending_submission",
    "submitted",
    "closed",
)

EDGES = {
    ("intake", "document_collection"),
    ("document_collection", "review"),
    ("review", "edits"),
    ("edits", "pending_submission"),
    ("edits", "review"),
    ("pending_submission", "submitted"),
    ("submitted", "closed"),
}

BUSINESS_TABLES = (
    "client",
    "user",
    "cases",
    "users_cases",
    "notes",
    "tasks",
    "documents",
    "notifications",
    "audit_log",
)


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


def migration_config():

    config = Config("migrations/alembic.ini")

    config.set_main_option(
        "script_location",
        "migrations",
    )

    return config


def migrate_up(revision):

    command.upgrade(migration_config(), revision)


def migrate_down(revision):

    command.downgrade(migration_config(), revision)


def execute(conn, statement, **params):

    return conn.execute(text(statement), params)

def seed_custom_workflow(conn, key):

    workflow_id = execute(
        conn,
        """
        INSERT INTO workflows (
            workflow_key, workflow_name, created_at
        )
        VALUES (:key, :key, '2026-01-01 09:00:00')
        RETURNING workflow_id
        """,
        key=key,
    ).scalar_one()

    version_id = execute(
        conn,
        """
        INSERT INTO workflow_versions (
            workflow_id, version_number, status, created_at
        )
        VALUES (
            :workflow_id, 1, 'published',
            '2026-01-01 09:00:00'
        )
        RETURNING workflow_version_id
        """,
        workflow_id=workflow_id,
    ).scalar_one()

    stage_ids = []

    for key, initial, terminal in [
        ("discovery", True, False),
        ("delivered", False, True),
    ]:

        stage_id = execute(
            conn,
            """
            INSERT INTO workflow_stages (
                workflow_version_id,
                stage_key,
                stage_name,
                is_initial,
                is_terminal
            )
            VALUES (
                :version, :key, :key, :initial, :terminal
            )
            RETURNING stage_id
            """,
            version=version_id,
            key=key,
            initial=initial,
            terminal=terminal,
        ).scalar_one()

        stage_ids.append(stage_id)

    execute(
        conn,
        """
        INSERT INTO workflow_transitions (
            workflow_version_id,
            from_stage_id,
            to_stage_id
        )
        VALUES (:version, :source, :target)
        """,
        version=version_id,
        source=stage_ids[0],
        target=stage_ids[1],
    )

    return version_id, stage_ids[0]
def seed_previous_schema():

    with db.engine.begin() as conn:

        user_ids = []

        for role in ["admin", "staff"]:

            user_id = execute(
                conn,
                """
                INSERT INTO "user" (
                    user_name, user_email, user_role,
                    is_active, user_password, created_at
                )
                VALUES (
                    :role, :email, :role,
                    TRUE, 'synthetic-not-for-login',
                    '2026-01-01 09:00:00'
                )
                RETURNING user_id
                """,
                role=role,
                email=f"{role}@example.invalid",
            ).scalar_one()

            user_ids.append(user_id)

        actor_id, recipient_id = user_ids

        client_id = execute(
            conn,
            """
            INSERT INTO client (
                client_first_name,
                client_lastname,
                client_phone,
                client_email,
                client_address,
                client_date_of_birth
            )
            VALUES (
                'Synthetic', 'Client',
                '0000000000',
                'client@example.invalid',
                'Synthetic address',
                '1990-01-01'
            )
            RETURNING client_id
            """,
        ).scalar_one()

        case_ids = {}

        for stage in STAGES:

            case_id = execute(
                conn,
                """
                INSERT INTO cases (
                    case_type, case_status, case_stage,
                    client_id, is_deleted,
                    created_at, updated_at
                )
                VALUES (
                    'VAWA', 'open', :stage,
                    :client_id, FALSE,
                    '2026-01-01 09:00:00',
                    '2026-01-02 10:00:00'
                )
                RETURNING case_id
                """,
                stage=stage,
                client_id=client_id,
            ).scalar_one()

            case_ids[stage] = case_id

        execute(
            conn,
            """
            INSERT INTO cases (
                case_type, case_status, case_stage,
                client_id, is_deleted,
                deleted_at, deleted_by,
                created_at, updated_at
            )
            VALUES (
                'VAWA', 'closed', 'review',
                :client_id, TRUE,
                '2026-01-03 11:00:00', :actor,
                '2026-01-01 09:00:00',
                '2026-01-03 11:00:00'
            )
            """,
            client_id=client_id,
            actor=actor_id,
        )

        case_id = case_ids["review"]

        execute(
            conn,
            """
            INSERT INTO users_cases (user_id, case_id)
            VALUES (:recipient, :case_id)
            """,
            recipient=recipient_id,
            case_id=case_id,
        )

        execute(
            conn,
            """
            INSERT INTO notes (
                note_title, note_content,
                case_id, created_by, created_at
            )
            VALUES (
                'Historical note', 'Preserve this note',
                :case_id, :actor, '2026-01-02 10:00:00'
            )
            """,
            case_id=case_id,
            actor=actor_id,
        )

        execute(
            conn,
            """
            INSERT INTO tasks (
                task_title, task_description,
                task_priority, task_status,
                case_id, created_by, assigned_to,
                created_at, updated_at
            )
            VALUES (
                'Historical task', 'Preserve this task',
                'normal', 'pending',
                :case_id, :actor, :recipient,
                '2026-01-02 10:00:00',
                '2026-01-02 10:00:00'
            )
            """,
            case_id=case_id,
            actor=actor_id,
            recipient=recipient_id,
        )

        content = b"%PDF-1.4\n%%EOF\n"

        execute(
            conn,
            """
            INSERT INTO documents (
                case_id, uploaded_by,
                original_filename, content_type,
                size_bytes, sha256, content, created_at
            )
            VALUES (
                :case_id, :actor,
                'historical.pdf', 'application/pdf',
                :size, :digest, :content,
                '2026-01-02 10:00:00'
            )
            """,
            case_id=case_id,
            actor=actor_id,
            size=len(content),
            digest=sha256(content).hexdigest(),
            content=content,
        )

        execute(
            conn,
            """
            INSERT INTO notifications (
                recipient_id, actor_id, case_id,
                event_type, created_at
            )
            VALUES (
                :recipient, :actor, :case_id,
                'case_assigned', '2026-01-02 10:00:00'
            )
            """,
            recipient=recipient_id,
            actor=actor_id,
            case_id=case_id,
        )

        execute(
            conn,
            """
            INSERT INTO audit_log (
                case_id, user_id, action,
                old_value, new_value, created_at
            )
            VALUES (
                :case_id, :actor, 'case_stage_changed',
                'document_collection', 'review',
                '2026-01-02 10:00:00'
            )
            """,
            case_id=case_id,
            actor=actor_id,
        )

        custom_version, custom_stage = seed_custom_workflow(
            conn,
            "unrelated_customer_workflow",
        )

    print("PASS: Historical business records seeded")

    return {
        "actor_id": actor_id,
        "recipient_id": recipient_id,
        "client_id": client_id,
        "case_ids": case_ids,
        "custom_version": custom_version,
        "custom_stage": custom_stage,
    }
def snapshot(exclude_legacy=False):

    result = {}

    workflow_filter = (
        "WHERE workflow_key != 'legacy_case_workflow'"
        if exclude_legacy else ""
    )

    version_filter = (
        """
        WHERE workflow_id IN (
            SELECT workflow_id
            FROM workflows
            WHERE workflow_key != 'legacy_case_workflow'
        )
        """
        if exclude_legacy else ""
    )

    graph_filter = (
        """
        WHERE workflow_version_id IN (
            SELECT v.workflow_version_id
            FROM workflow_versions AS v
            JOIN workflows AS w
                ON w.workflow_id = v.workflow_id
            WHERE w.workflow_key != 'legacy_case_workflow'
        )
        """
        if exclude_legacy else ""
    )

    queries = {
        table: f"SELECT to_jsonb(t) FROM {table} AS t"
        for table in BUSINESS_TABLES
        if table not in ("cases", "user")
    }

    queries["user"] = 'SELECT to_jsonb(t) FROM "user" AS t'

    queries["cases"] = """
        SELECT
            to_jsonb(t)
                - 'workflow_version_id'
                - 'current_stage_id'
        FROM cases AS t
    """

    queries["workflows"] = (
        "SELECT to_jsonb(t) FROM workflows AS t "
        + workflow_filter
    )

    queries["workflow_versions"] = (
        "SELECT to_jsonb(t) FROM workflow_versions AS t "
        + version_filter
    )

    for table in [
        "workflow_stages",
        "workflow_transitions",
    ]:

        queries[table] = (
            f"SELECT to_jsonb(t) FROM {table} AS t "
            + graph_filter
        )

    with db.engine.connect() as conn:

        for name, query in queries.items():

            result[name] = execute(
                conn,
                query + " ORDER BY 1",
            ).scalars().all()

    return result


def verify_schema(expanded):

    inspector = inspect(db.engine)

    columns = {
        column["name"]
        for column in inspector.get_columns("cases")
    }

    for name in [
        "workflow_version_id",
        "current_stage_id",
    ]:

        assert (name in columns) == expanded

    indexes = {
        item["name"]
        for item in inspector.get_indexes("cases")
    }

    assert (
        "ix_cases_workflow_stage" in indexes
    ) == expanded

    checks = {
        item["name"]
        for item in inspector.get_check_constraints("cases")
    }

    assert (
        "ck_cases_workflow_reference_pair" in checks
    ) == expanded

    foreign_keys = {
        item["name"]
        for item in inspector.get_foreign_keys("cases")
    }

    assert (
        "fk_cases_workflow_stage" in foreign_keys
    ) == expanded
def expect_migration_failure(operation, expected_message):

    previous_revision = current_revision()

    previous_snapshot = snapshot()

    try:

        operation()

    except RuntimeError as exc:

        assert expected_message in str(exc), str(exc)

    else:

        raise AssertionError(
            "Migration unexpectedly succeeded"
        )

    assert current_revision() == previous_revision
    assert snapshot() == previous_snapshot


def validate_upgrade_failures(data):

    case_id = data["case_ids"]["review"]

    # Scenario 1: unmapped legacy stage.

    with db.engine.begin() as conn:

        execute(
            conn,
            """
            UPDATE cases
            SET case_stage = 'unsupported_stage'
            WHERE case_id = :id
            """,
            id=case_id,
        )

    expect_migration_failure(
        lambda: migrate_up(TARGET),
        "unsupported stage value",
    )

    verify_schema(expanded=False)

    with db.engine.begin() as conn:

        execute(
            conn,
            """
            UPDATE cases
            SET case_stage = 'review'
            WHERE case_id = :id
            """,
            id=case_id,
        )

    print("PASS: Unknown stage rejected without partial changes")

    # Scenario 2: reserved key collision.

    with db.engine.begin() as conn:

        execute(
            conn,
            """
            INSERT INTO workflows (
                workflow_key, workflow_name, created_at
            )
            VALUES (
                :key, 'Collision test',
                '2026-01-01 09:00:00'
            )
            """,
            key=LEGACY_KEY,
        )

    expect_migration_failure(
        lambda: migrate_up(TARGET),
        "reserved workflow key already exists",
    )

    verify_schema(expanded=False)

    with db.engine.begin() as conn:

        execute(
            conn,
            """
            DELETE FROM workflows
            WHERE workflow_key = :key
            """,
            key=LEGACY_KEY,
        )

    print("PASS: Reserved workflow key collision rejected")

    # Scenario 3: failure after backfill SQL executes.

    def fail_after_backfill(
        conn,
        cursor,
        statement,
        parameters,
        context,
        executemany,
    ):

        normalized = " ".join(
            statement.lower().split()
        )

        if normalized.startswith(
            "update cases as c set workflow_version_id"
        ):

            raise RuntimeError(
                "Injected failure after backfill"
            )

    engine = db.engine

    event.listen(
        engine,
        "after_cursor_execute",
        fail_after_backfill,
    )

    try:

        expect_migration_failure(
            lambda: migrate_up(TARGET),
            "Injected failure after backfill",
        )

    finally:

        event.remove(
            engine,
            "after_cursor_execute",
            fail_after_backfill,
        )

    verify_schema(expanded=False)

    print("PASS: Late migration failure rolled back DDL and data")

def legacy_version_id():

    with db.engine.connect() as conn:

        return execute(
            conn,
            """
            SELECT v.workflow_version_id
            FROM workflow_versions AS v
            JOIN workflows AS w
                ON w.workflow_id = v.workflow_id
            WHERE w.workflow_key = :key
              AND v.version_number = 1
              AND v.status = 'published'
            """,
            key=LEGACY_KEY,
        ).scalar_one()


def verify_backfill(original_snapshot):

    assert current_revision() == TARGET

    verify_schema(expanded=True)

    assert snapshot(exclude_legacy=True) == original_snapshot

    version_id = legacy_version_id()

    with db.engine.connect() as conn:

        stages = execute(
            conn,
            """
            SELECT stage_id, stage_key,
                   is_initial, is_terminal
            FROM workflow_stages
            WHERE workflow_version_id = :version
            """,
            version=version_id,
        ).all()

        transitions = execute(
            conn,
            """
            SELECT from_stage_id, to_stage_id
            FROM workflow_transitions
            WHERE workflow_version_id = :version
            """,
            version=version_id,
        ).all()

        assert len(stages) == 7
        assert len(transitions) == 7

        keys = {
            stage.stage_id: stage.stage_key
            for stage in stages
        }

        assert set(keys.values()) == set(STAGES)

        assert {
            (keys[t.from_stage_id], keys[t.to_stage_id])
            for t in transitions
        } == EDGES

        assert {
            s.stage_key for s in stages if s.is_initial
        } == {"intake"}

        assert {
            s.stage_key for s in stages if s.is_terminal
        } == {"closed"}

        validate_workflow_graph(
            stage_ids=set(keys),
            initial_stage_ids={
                s.stage_id for s in stages if s.is_initial
            },
            terminal_stage_ids={
                s.stage_id for s in stages if s.is_terminal
            },
            transitions=[
                (t.from_stage_id, t.to_stage_id)
                for t in transitions
            ],
        )

        cases = execute(
            conn,
            """
            SELECT c.case_id, c.case_stage,
                   c.workflow_version_id,
                   c.current_stage_id,
                   c.is_deleted,
                   s.stage_key
            FROM cases AS c
            LEFT JOIN workflow_stages AS s
                ON s.stage_id = c.current_stage_id
                AND s.workflow_version_id =
                    c.workflow_version_id
            """
        ).all()

        assert len(cases) == 8

        for case in cases:

            assert case.workflow_version_id == version_id
            assert case.current_stage_id is not None
            assert case.case_stage == case.stage_key

        assert sum(
            case.is_deleted is True
            for case in cases
        ) == 1

    print("PASS: Existing case states and deletion flags preserved")
    print("PASS: Historical business data preserved")
    print("PASS: Unrelated workflow configuration preserved")
    print("PASS: Seeded compatibility graph validated by BFS")

    return version_id
def case_links():

    with db.engine.connect() as conn:

        return execute(
            conn,
            """
            SELECT case_id, workflow_version_id,
                   current_stage_id, case_stage
            FROM cases
            ORDER BY case_id
            """
        ).all()


def verify_case_constraints(data):

    case_id = data["case_ids"]["review"]

    previous_links = case_links()

    scenarios = [
        (
            """
            UPDATE cases
            SET current_stage_id = NULL
            WHERE case_id = :id
            """,
            "23514",
            "ck_cases_workflow_reference_pair",
        ),
        (
            """
            UPDATE cases
            SET workflow_version_id = NULL
            WHERE case_id = :id
            """,
            "23514",
            "ck_cases_workflow_reference_pair",
        ),
        (
            """
            UPDATE cases
            SET current_stage_id = :custom_stage
            WHERE case_id = :id
            """,
            "23503",
            "fk_cases_workflow_stage",
        ),
    ]

    for statement, sqlstate, constraint in scenarios:

        try:

            with db.engine.begin() as conn:

                execute(
                    conn,
                    statement,
                    id=case_id,
                    custom_stage=data["custom_stage"],
                )

        except IntegrityError as exc:

            assert exc.orig.pgcode == sqlstate

            assert exc.orig.diag.constraint_name == (
                constraint
            )

        else:

            raise AssertionError(
                "Expected database constraint violation"
            )

        assert case_links() == previous_links

        print(f"PASS: PostgreSQL rejected {constraint}")
def verify_downgrade_guards(data, version_id):

    case_id = data["case_ids"]["review"]

    with db.engine.connect() as conn:

        review_stage_id = execute(
            conn,
            """
            SELECT stage_id
            FROM workflow_stages
            WHERE workflow_version_id = :version
              AND stage_key = 'review'
            """,
            version=version_id,
        ).scalar_one()

    # Scenario 1: case associated with custom workflow.

    with db.engine.begin() as conn:

        execute(
            conn,
            """
            UPDATE cases
            SET workflow_version_id = :version,
                current_stage_id = :stage,
                case_stage = 'discovery'
            WHERE case_id = :id
            """,
            version=data["custom_version"],
            stage=data["custom_stage"],
            id=case_id,
        )

    links = case_links()

    expect_migration_failure(
        lambda: migrate_down(BASE),
        "incompatible case",
    )

    verify_schema(expanded=True)
    assert case_links() == links

    print("PASS: Unsafe custom-workflow downgrade rejected")

    # Restore the original assignment.

    with db.engine.begin() as conn:

        execute(
            conn,
            """
            UPDATE cases
            SET workflow_version_id = :version,
                current_stage_id = :stage,
                case_stage = 'review'
            WHERE case_id = :id
            """,
            version=version_id,
            stage=review_stage_id,
            id=case_id,
        )

    # Scenario 2: legacy mirror drift.

    with db.engine.begin() as conn:

        execute(
            conn,
            """
            UPDATE cases
            SET case_stage = 'edits'
            WHERE case_id = :id
            """,
            id=case_id,
        )

    links = case_links()

    expect_migration_failure(
        lambda: migrate_down(BASE),
        "incompatible case",
    )

    verify_schema(expanded=True)
    assert case_links() == links

    with db.engine.begin() as conn:

        execute(
            conn,
            """
            UPDATE cases
            SET case_stage = 'review'
            WHERE case_id = :id
            """,
            id=case_id,
        )

    print("PASS: Stage mirror drift downgrade rejected")

    # Scenario 3: unsupported unlinked legacy case.

    with db.engine.begin() as conn:

        invalid_case = execute(
            conn,
            """
            INSERT INTO cases (
                case_type, case_status, case_stage,
                client_id, is_deleted
            )
            VALUES (
                'VAWA', 'open', 'unsupported_stage',
                :client_id, FALSE
            )
            RETURNING case_id
            """,
            client_id=data["client_id"],
        ).scalar_one()

    links = case_links()

    expect_migration_failure(
        lambda: migrate_down(BASE),
        "unsupported legacy stage values",
    )

    verify_schema(expanded=True)
    assert case_links() == links

    with db.engine.begin() as conn:

        execute(
            conn,
            "DELETE FROM cases WHERE case_id = :id",
            id=invalid_case,
        )

    print("PASS: Unsupported unlinked stage downgrade rejected")
def run_operation(operation, version_id, data):

    if operation == "retire":

        return retire_workflow_version(version_id)

    if operation == "create":

        return add_case(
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

    raise ValueError("Unknown experiment operation")


def race_worker(
    app,
    operation,
    version_id,
    data,
    ready,
    release=None,
):

    with app.app_context():

        try:

            pid = prepare_transaction()

            if release is not None:

                lock_workflow_version(version_id)

            else:

                cached_version = db.session.get(
                    WorkflowVersion,
                    version_id,
                )

                assert cached_version.status == "published"

            ready.put(pid)

            if release is not None:

                if not release.wait(timeout=15):

                    raise TimeoutError(
                        "Race release signal not received"
                    )

            result = run_operation(
                operation,
                version_id,
                data,
            )

            assert not db.session().in_transaction()

            return result

        finally:

            db.session.remove()
def run_race(
    app,
    version_id,
    data,
    winner,
    waiter,
):

    winner_ready = Queue()
    waiter_ready = Queue()

    release = Event()

    with ThreadPoolExecutor(max_workers=2) as executor:

        first = executor.submit(
            race_worker,
            app,
            winner,
            version_id,
            data,
            winner_ready,
            release,
        )

        try:

            holder_pid = winner_ready.get(timeout=5)

            second = executor.submit(
                race_worker,
                app,
                waiter,
                version_id,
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

        first_result = first.result(timeout=30)
        second_result = second.result(timeout=30)

    return first_result, second_result

def workload_counts():

    with db.engine.connect() as conn:

        return {
            table: execute(
                conn,
                f"SELECT COUNT(*) FROM {table}",
            ).scalar_one()
            for table in (
                "cases",
                "users_cases",
                "notifications",
            )
        }


def verify_retired(version_id):

    with db.engine.connect() as conn:

        status = execute(
            conn,
            """
            SELECT status
            FROM workflow_versions
            WHERE workflow_version_id = :version
            """,
            version=version_id,
        ).scalar_one()

        assert status == "retired"


def validate_concurrency(app, data):

    with db.engine.begin() as conn:

        version_a, initial_a = seed_custom_workflow(
            conn,
            "creation_wins",
        )

        version_b, initial_b = seed_custom_workflow(
            conn,
            "retirement_wins",
        )

    # Scenario A: case creation wins.

    before = workload_counts()

    created, retired = run_race(
        app,
        version_a,
        data,
        winner="create",
        waiter="retire",
    )

    payload, status = created

    assert status == 201
    assert retired["status"] == "retired"

    case_id = payload["case_id"]

    assert payload["workflow_version_id"] == version_a
    assert payload["current_stage_id"] == initial_a
    assert payload["case_stage"] == "discovery"

    verify_retired(version_a)

    with db.engine.connect() as conn:

        persisted = execute(
            conn,
            """
            SELECT workflow_version_id,
                   current_stage_id,
                   case_stage
            FROM cases
            WHERE case_id = :id
            """,
            id=case_id,
        ).one()

        assert tuple(persisted) == (
            version_a,
            initial_a,
            "discovery",
        )

        assignments = execute(
            conn,
            """
            SELECT user_id
            FROM users_cases
            WHERE case_id = :id
            """,
            id=case_id,
        ).scalars().all()

        assert assignments == [data["recipient_id"]]

        notification = execute(
            conn,
            """
            SELECT recipient_id, actor_id, event_type
            FROM notifications
            WHERE case_id = :id
            """,
            id=case_id,
        ).one()

        assert tuple(notification) == (
            data["recipient_id"],
            data["actor_id"],
            "case_assigned",
        )

    after = workload_counts()

    assert after == {
        table: count + 1
        for table, count in before.items()
    }

    print("PASS: Creation wins; case and notification preserved")
    print("PASS: Existing case remains pinned to retired version")

    # Scenario B: retirement wins.

    before = workload_counts()

    retired, rejected = run_race(
        app,
        version_b,
        data,
        winner="retire",
        waiter="create",
    )

    payload, status = rejected

    assert retired["status"] == "retired"
    assert status == 409

    assert payload["error"] == (
        "workflow_version_not_published"
    )

    verify_retired(version_b)

    assert workload_counts() == before

    print("PASS: Retirement wins; case creation rejected")
    print("PASS: No partial case, assignment or notification")
def main():

    if not __debug__:

        raise RuntimeError(
            "Validation requires Python assertions"
        )

    app = build_app()

    with app.app_context():

        verify_database()

        # Establish historical schema and records.

        migrate_up(BASE)

        assert current_revision() == BASE

        verify_schema(expanded=False)

        data = seed_previous_schema()

        original_snapshot = snapshot()

        # Deliberately fail three migrations.

        validate_upgrade_failures(data)

        assert snapshot() == original_snapshot

        # Apply the successful migration.

        migrate_up(TARGET)

        version_id = verify_backfill(
            original_snapshot
        )

        verify_case_constraints(data)

        # Prove unsafe downgrade attempts are rejected.

        verify_downgrade_guards(
            data,
            version_id,
        )

        verify_backfill(original_snapshot)

        # Execute safe downgrade.

        migrate_down(BASE)

        assert current_revision() == BASE

        verify_schema(expanded=False)

        assert snapshot() == original_snapshot

        print("PASS: Safe downgrade preserved historical records")

        # Reapply migration.

        migrate_up(TARGET)

        verify_backfill(original_snapshot)

        print("PASS: Migration successfully reapplied")

        # Execute actual PostgreSQL contention tests.

        validate_concurrency(app, data)

        assert current_revision() == TARGET

        print("PASS: M5-04 PostgreSQL validation completed")


if __name__ == "__main__":

    main()
