import secrets

from getpass import getpass

from flask_migrate import upgrade, downgrade
from sqlalchemy import URL, inspect, text
from sqlalchemy.exc import IntegrityError

from app import create_app
from app.extensions.extensions import db
from app.models.models import Workflow, WorkflowVersion


DATABASE = "client_intake_workflows_test"
ROLE = "client_perf_user"

BASE_REVISION = "a118c4e04b01"
TARGET_REVISION = "a120c4e05a01"

NEW_TABLES = {"workflows", "workflow_versions"}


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


def verify_database():

    with db.engine.connect() as connection:

        identity = connection.execute(
            text("SELECT current_database(), current_user")
        ).one()

        if tuple(identity) != (DATABASE, ROLE):
            raise RuntimeError("Unsafe database connection")

    if inspect(db.engine).get_table_names(schema="public"):
        raise RuntimeError("Expected an empty test database")

    print("PASS: Isolated database verified")

def current_revision():

    with db.engine.connect() as connection:

        return connection.execute(
            text("SELECT version_num FROM alembic_version")
        ).scalar_one()


def validate_migration():

    upgrade(revision=BASE_REVISION)

    assert current_revision() == BASE_REVISION

    original_tables = set(
        inspect(db.engine).get_table_names()
    )

    assert not NEW_TABLES.intersection(original_tables)

    print("PASS: Previous schema verified")

    upgrade(revision=TARGET_REVISION)

    assert current_revision() == TARGET_REVISION

    assert set(
        inspect(db.engine).get_table_names()
    ) == original_tables | NEW_TABLES

    print("PASS: Workflow migration applied")

    downgrade(revision=BASE_REVISION)

    assert current_revision() == BASE_REVISION

    assert set(
        inspect(db.engine).get_table_names()
    ) == original_tables

    print("PASS: Workflow downgrade completed")

    upgrade(revision=TARGET_REVISION)

    assert current_revision() == TARGET_REVISION

    assert set(
        inspect(db.engine).get_table_names()
    ) == original_tables | NEW_TABLES

    print("PASS: Workflow migration reapplied")

def validate_schema():

    inspector = inspect(db.engine)

    for table in NEW_TABLES:

        columns = inspector.get_columns(table)

        assert all(
            not column["nullable"]
            for column in columns
        )

    workflow_constraints = {
        constraint["name"]: constraint["column_names"]
        for constraint in inspector.get_unique_constraints(
            "workflows"
        )
    }

    assert workflow_constraints["uq_workflows_key"] == [
        "workflow_key"
    ]

    version_constraints = {
        constraint["name"]: constraint["column_names"]
        for constraint in inspector.get_unique_constraints(
            "workflow_versions"
        )
    }

    assert version_constraints[
        "uq_workflow_versions_number"
    ] == ["workflow_id", "version_number"]

    checks = {
        constraint["name"]
        for constraint in inspector.get_check_constraints(
            "workflow_versions"
        )
    }

    assert "ck_workflow_versions_positive_number" in checks
    assert "ck_workflow_versions_status" in checks

    foreign_keys = inspector.get_foreign_keys(
        "workflow_versions"
    )

    assert len(foreign_keys) == 1

    foreign_key = foreign_keys[0]

    assert foreign_key["constrained_columns"] == ["workflow_id"]
    assert foreign_key["referred_table"] == "workflows"
    assert foreign_key["referred_columns"] == ["workflow_id"]

    print("PASS: PostgreSQL schema verified")

def validate_persistence():

    first = Workflow(
        workflow_key="immigration",
        workflow_name="Immigration workflow",
    )

    second = Workflow(
        workflow_key="software_delivery",
        workflow_name="Software delivery",
    )

    db.session.add_all([first, second])
    db.session.flush()

    first_id = first.workflow_id
    second_id = second.workflow_id

    versions = [
        WorkflowVersion(
            workflow_id=first_id,
            version_number=1,
            status="published",
        ),
        WorkflowVersion(
            workflow_id=first_id,
            version_number=2,
        ),
        WorkflowVersion(
            workflow_id=second_id,
            version_number=1,
            status="retired",
        ),
    ]

    db.session.add_all(versions)
    db.session.commit()

    db.session.remove()

    persisted = db.session.scalars(
        db.select(WorkflowVersion)
        .where(WorkflowVersion.workflow_id == first_id)
        .order_by(WorkflowVersion.version_number)
    ).all()

    assert len(persisted) == 2
    assert persisted[0].status == "published"
    assert persisted[1].status == "draft"

    assert db.session.query(Workflow).count() == 2
    assert db.session.query(WorkflowVersion).count() == 3

    db.session.remove()

    print("PASS: Workflows persisted")
    print("PASS: Multiple versions persisted")
    print("PASS: Default draft status verified")
    print("PASS: Shared version numbers verified")

    return first_id

def expect_integrity_error(record, expected_code):

    db.session.add(record)

    try:

        db.session.flush()

    except IntegrityError as exc:

        actual_code = exc.orig.pgcode

        if actual_code != expected_code:
            raise AssertionError(
                f"Expected {expected_code}, got {actual_code}"
            ) from exc

    else:

        raise AssertionError(
            "Expected an integrity violation"
        )

    finally:

        db.session.rollback()


def validate_constraints(workflow_id):

    expect_integrity_error(
        Workflow(
            workflow_key="immigration",
            workflow_name="Duplicate workflow",
        ),
        "23505",
    )

    print("PASS: Duplicate workflow key rejected")

    expect_integrity_error(
        WorkflowVersion(
            workflow_id=workflow_id,
            version_number=1,
        ),
        "23505",
    )

    print("PASS: Duplicate workflow version rejected")

    for number in [0, -1]:

        expect_integrity_error(
            WorkflowVersion(
                workflow_id=workflow_id,
                version_number=number,
            ),
            "23514",
        )

    print("PASS: Invalid version numbers rejected")

    expect_integrity_error(
        WorkflowVersion(
            workflow_id=workflow_id,
            version_number=3,
            status="unknown",
        ),
        "23514",
    )

    print("PASS: Invalid lifecycle status rejected")

    expect_integrity_error(
        WorkflowVersion(
            workflow_id=2_147_483_647,
            version_number=1,
        ),
        "23503",
    )

    print("PASS: Invalid foreign key rejected")

    expect_integrity_error(
        Workflow(
            workflow_key="invalid_name",
            workflow_name=None,
        ),
        "23502",
    )

    print("PASS: NOT NULL constraint enforced")

    assert db.session.query(Workflow).count() == 2
    assert db.session.query(WorkflowVersion).count() == 3

    print("PASS: Previously committed records preserved")

def main():

    with app.app_context():

        verify_database()

        validate_migration()

        validate_schema()

        workflow_id = validate_persistence()

        validate_constraints(workflow_id)

        print("PASS: M5-01 PostgreSQL validation completed")


if __name__ == "__main__":
    main()