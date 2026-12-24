import secrets

from getpass import getpass

from flask_migrate import upgrade, downgrade

from sqlalchemy import URL, inspect, text
from sqlalchemy.exc import IntegrityError

from app import create_app
from app.extensions.extensions import db

from app.models.models import (
    Workflow,
    WorkflowVersion,
    WorkflowStage,
    WorkflowTransition,
)


DATABASE = "client_intake_workflow_graph_test"
ROLE = "client_perf_user"

BASE_REVISION = "a120c4e05a01"
TARGET_REVISION = "a122c4e05b01"

NEW_TABLES = {
    "workflow_stages",
    "workflow_transitions",
}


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
            text(
                "SELECT current_database(), current_user"
            )
        ).one()

        if tuple(identity) != (DATABASE, ROLE):
            raise RuntimeError("Unsafe database connection")

    if inspect(db.engine).get_table_names(schema="public"):
        raise RuntimeError("Expected an empty test database")

    print("PASS: Isolated PostgreSQL database verified")

def seed_workflow_definitions():

    immigration = Workflow(
        workflow_key="immigration",
        workflow_name="Immigration workflow",
    )

    software = Workflow(
        workflow_key="software_delivery",
        workflow_name="Software delivery",
    )

    db.session.add_all([immigration, software])
    db.session.flush()

    versions = [
        WorkflowVersion(
            workflow_id=immigration.workflow_id,
            version_number=1,
        ),
        WorkflowVersion(
            workflow_id=immigration.workflow_id,
            version_number=2,
        ),
        WorkflowVersion(
            workflow_id=software.workflow_id,
            version_number=1,
        ),
    ]

    db.session.add_all(versions)
    db.session.flush()

    version_ids = tuple(
        version.workflow_version_id
        for version in versions
    )

    db.session.commit()
    db.session.remove()

    print("PASS: Previous workflow definitions seeded")

    return version_ids

def current_revision():

    with db.engine.connect() as connection:

        return connection.scalar(
            text(
                "SELECT version_num FROM alembic_version"
            )
        )


def snapshot_definitions():

    with db.engine.connect() as connection:

        workflows = connection.execute(
            text(
                "SELECT * FROM workflows "
                "ORDER BY workflow_id"
            )
        ).all()

        versions = connection.execute(
            text(
                "SELECT * FROM workflow_versions "
                "ORDER BY workflow_version_id"
            )
        ).all()

    return (
        [tuple(row) for row in workflows],
        [tuple(row) for row in versions],
    )


def validate_migration():

    upgrade(revision=BASE_REVISION)

    assert current_revision() == BASE_REVISION

    original_tables = set(
        inspect(db.engine).get_table_names()
    )

    assert not NEW_TABLES.intersection(original_tables)

    version_ids = seed_workflow_definitions()

    original_data = snapshot_definitions()

    upgrade(revision=TARGET_REVISION)

    assert current_revision() == TARGET_REVISION

    assert set(
        inspect(db.engine).get_table_names()
    ) == original_tables | NEW_TABLES

    assert snapshot_definitions() == original_data

    print("PASS: Upgrade preserved existing definitions")

    downgrade(revision=BASE_REVISION)

    assert current_revision() == BASE_REVISION

    assert set(
        inspect(db.engine).get_table_names()
    ) == original_tables

    assert snapshot_definitions() == original_data

    print("PASS: Downgrade preserved existing definitions")

    upgrade(revision=TARGET_REVISION)

    assert current_revision() == TARGET_REVISION

    assert set(
        inspect(db.engine).get_table_names()
    ) == original_tables | NEW_TABLES

    assert snapshot_definitions() == original_data

    print("PASS: Re-upgrade preserved existing definitions")

    return version_ids

def validate_schema():

    inspector = inspect(db.engine)

    stage_uniques = {
        constraint["name"]: constraint["column_names"]
        for constraint in inspector.get_unique_constraints(
            "workflow_stages"
        )
    }

    assert stage_uniques[
        "uq_workflow_stages_key"
    ] == ["workflow_version_id", "stage_key"]

    assert stage_uniques[
        "uq_workflow_stages_version_stage"
    ] == ["workflow_version_id", "stage_id"]

    transition_uniques = {
        constraint["name"]: constraint["column_names"]
        for constraint in inspector.get_unique_constraints(
            "workflow_transitions"
        )
    }

    assert transition_uniques[
        "uq_workflow_transitions_edge"
    ] == [
        "workflow_version_id",
        "from_stage_id",
        "to_stage_id",
    ]

    foreign_keys = {
        constraint["name"]: constraint
        for constraint in inspector.get_foreign_keys(
            "workflow_transitions"
        )
    }

    for name, endpoint in [
        ("fk_workflow_transitions_source", "from_stage_id"),
        ("fk_workflow_transitions_target", "to_stage_id"),
    ]:

        foreign_key = foreign_keys[name]

        assert foreign_key["constrained_columns"] == [
            "workflow_version_id",
            endpoint,
        ]

        assert foreign_key["referred_table"] == (
            "workflow_stages"
        )

        assert foreign_key["referred_columns"] == [
            "workflow_version_id",
            "stage_id",
        ]

    checks = {
        constraint["name"]
        for constraint in inspector.get_check_constraints(
            "workflow_transitions"
        )
    }

    assert "ck_workflow_transitions_no_self_loop" in checks

    for table in NEW_TABLES:

        assert all(
            not column["nullable"]
            for column in inspector.get_columns(table)
        )

    print("PASS: Composite constraints verified")
    print("PASS: Both composite foreign keys verified")
    print("PASS: Required columns verified")

def create_stage(version_id, key, name):

    stage = WorkflowStage(
        workflow_version_id=version_id,
        stage_key=key,
        stage_name=name,
    )

    db.session.add(stage)
    db.session.flush()

    return stage.stage_id


def create_transition(version_id, source, target):

    transition = WorkflowTransition(
        workflow_version_id=version_id,
        from_stage_id=source,
        to_stage_id=target,
    )

    db.session.add(transition)

    return transition


def validate_persistence(version_ids):

    first, second, software = version_ids

    intake = create_stage(first, "intake", "Intake")
    review = create_stage(first, "review", "Review")
    edits = create_stage(first, "edits", "Edits")

    intake_v2 = create_stage(
        second, "intake", "Updated intake"
    )

    review_v2 = create_stage(
        second, "review", "Updated review"
    )

    development = create_stage(
        software, "development", "Development"
    )

    qa = create_stage(software, "qa", "Quality assurance")

    create_transition(first, intake, review)
    create_transition(first, review, edits)
    create_transition(first, edits, review)

    create_transition(second, intake_v2, review_v2)

    create_transition(software, development, qa)
    create_transition(software, qa, development)

    db.session.commit()
    db.session.remove()

    assert db.session.query(WorkflowStage).count() == 7
    assert db.session.query(WorkflowTransition).count() == 6

    destinations = db.session.scalars(
        db.select(WorkflowTransition.to_stage_id)
        .where(
            WorkflowTransition.workflow_version_id == first,
            WorkflowTransition.from_stage_id == review,
        )
    ).all()

    assert destinations == [edits]

    db.session.remove()

    print("PASS: Seven workflow stages persisted")
    print("PASS: Six directed transitions persisted")
    print("PASS: Stage keys reused across versions")
    print("PASS: Legitimate rework cycles persisted")
    print("PASS: Allowed destination query verified")

    return {
        "version": first,
        "intake": intake,
        "review": review,
        "foreign_stage": intake_v2,
        "software_stage": development,
    }
def expect_integrity_error(
    record,
    expected_code,
    expected_constraint=None,
):

    db.session.add(record)

    try:

        db.session.flush()

    except IntegrityError as exc:

        assert exc.orig.pgcode == expected_code

        if expected_constraint is not None:

            assert (
                exc.orig.diag.constraint_name
                == expected_constraint
            )

    else:

        raise AssertionError(
            "Expected an integrity violation"
        )

    finally:

        db.session.rollback()

def validate_constraints(ids):

    version = ids["version"]
    intake = ids["intake"]
    review = ids["review"]
    foreign_stage = ids["foreign_stage"]

    expect_integrity_error(
        WorkflowStage(
            workflow_version_id=version,
            stage_key="intake",
            stage_name="Duplicate intake",
        ),
        "23505",
        "uq_workflow_stages_key",
    )

    print("PASS: Duplicate stage key rejected")

    expect_integrity_error(
        WorkflowStage(
            workflow_version_id=2_147_483_647,
            stage_key="orphan",
            stage_name="Orphan stage",
        ),
        "23503",
    )

    print("PASS: Nonexistent workflow version rejected")

    expect_integrity_error(
        WorkflowTransition(
            workflow_version_id=version,
            from_stage_id=intake,
            to_stage_id=review,
        ),
        "23505",
        "uq_workflow_transitions_edge",
    )

    print("PASS: Duplicate directed transition rejected")

    expect_integrity_error(
        WorkflowTransition(
            workflow_version_id=version,
            from_stage_id=intake,
            to_stage_id=intake,
        ),
        "23514",
        "ck_workflow_transitions_no_self_loop",
    )

    print("PASS: Self-transition rejected")

    expect_integrity_error(
        WorkflowTransition(
            workflow_version_id=version,
            from_stage_id=foreign_stage,
            to_stage_id=review,
        ),
        "23503",
        "fk_workflow_transitions_source",
    )

    print("PASS: Cross-version source rejected")

    expect_integrity_error(
        WorkflowTransition(
            workflow_version_id=version,
            from_stage_id=intake,
            to_stage_id=foreign_stage,
        ),
        "23503",
        "fk_workflow_transitions_target",
    )

    print("PASS: Cross-version destination rejected")

    expect_integrity_error(
        WorkflowTransition(
            workflow_version_id=version,
            from_stage_id=intake,
            to_stage_id=ids["software_stage"],
        ),
        "23503",
        "fk_workflow_transitions_target",
    )

    print("PASS: Cross-workflow transition rejected")

    expect_integrity_error(
        WorkflowTransition(
            workflow_version_id=version,
            from_stage_id=intake,
            to_stage_id=None,
        ),
        "23502",
    )

    print("PASS: NULL destination rejected")

    assert db.session.query(Workflow).count() == 2
    assert db.session.query(WorkflowVersion).count() == 3
    assert db.session.query(WorkflowStage).count() == 7
    assert db.session.query(WorkflowTransition).count() == 6

    db.session.remove()

    print("PASS: Previously committed records preserved")

def main():

    app = build_app()

    with app.app_context():

        verify_database()

        version_ids = validate_migration()

        validate_schema()

        ids = validate_persistence(version_ids)

        validate_constraints(ids)

        print(
            "PASS: M5-02 PostgreSQL validation completed"
        )


if __name__ == "__main__":
    main()