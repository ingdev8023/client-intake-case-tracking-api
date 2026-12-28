
import pytest

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.extensions.extensions import db

from app.models.models import (
    Case,
    Workflow,
    WorkflowVersion,
    WorkflowStage,
)


@pytest.fixture()
def case_workflow_data(new_case):

    db.session.execute(
        text("PRAGMA foreign_keys = ON")
    )

    assert db.session.execute(
        text("PRAGMA foreign_keys")
    ).scalar_one() == 1

    case_id = new_case.case_id

    workflow = Workflow(
        workflow_key="case_operations",
        workflow_name="Case operations",
    )

    db.session.add(workflow)
    db.session.flush()

    versions = [
        WorkflowVersion(
            workflow_id=workflow.workflow_id,
            version_number=number,
        )
        for number in [1, 2]
    ]

    db.session.add_all(versions)
    db.session.flush()

    stages = [
        WorkflowStage(
            workflow_version_id=version.workflow_version_id,
            stage_key="intake",
            stage_name="Intake",
            is_initial=True,
        )
        for version in versions
    ]

    db.session.add_all(stages)
    db.session.flush()

    result = {
        "case_id": case_id,
        "version_1": versions[0].workflow_version_id,
        "version_2": versions[1].workflow_version_id,
        "stage_1": stages[0].stage_id,
        "stage_2": stages[1].stage_id,
    }

    db.session.commit()
    db.session.remove()

    return result

def test_legacy_case_remains_valid(new_case):

    assert new_case.workflow_version_id is None
    assert new_case.current_stage_id is None

    assert new_case.case_stage == "intake"

    serialized = new_case.serialize()

    assert serialized["workflow_version_id"] is None
    assert serialized["current_stage_id"] is None
    assert serialized["case_stage"] == "intake"

def test_case_can_reference_workflow_stage(
    case_workflow_data,
):

    data = case_workflow_data

    db.session.execute(
        db.update(Case)
        .where(Case.case_id == data["case_id"])
        .values(
            workflow_version_id=data["version_1"],
            current_stage_id=data["stage_1"],
        )
    )

    db.session.commit()
    db.session.remove()

    persisted = db.session.get(
        Case,
        data["case_id"],
    )

    assert persisted.workflow_version_id == (
        data["version_1"]
    )

    assert persisted.current_stage_id == (
        data["stage_1"]
    )

    assert persisted.case_stage == "intake"

    serialized = persisted.serialize()

    assert serialized["workflow_version_id"] == (
        data["version_1"]
    )

    assert serialized["current_stage_id"] == (
        data["stage_1"]
    )


def test_case_cannot_reference_stage_from_other_version(
    case_workflow_data,
):

    data = case_workflow_data

    with pytest.raises(IntegrityError):

        db.session.execute(
            db.update(Case)
            .where(Case.case_id == data["case_id"])
            .values(
                workflow_version_id=data["version_1"],
                current_stage_id=data["stage_2"],
            )
        )

        db.session.commit()

    db.session.rollback()

    persisted = db.session.get(
        Case,
        data["case_id"],
    )

    assert persisted.workflow_version_id is None
    assert persisted.current_stage_id is None

@pytest.mark.parametrize(
    "missing_field",
    ["workflow_version_id", "current_stage_id"],
)
def test_case_requires_both_workflow_references(
    case_workflow_data,
    missing_field,
):

    data = case_workflow_data

    values = {
        "workflow_version_id": data["version_1"],
        "current_stage_id": data["stage_1"],
    }

    values[missing_field] = None

    with pytest.raises(IntegrityError):

        db.session.execute(
            db.update(Case)
            .where(Case.case_id == data["case_id"])
            .values(**values)
        )

        db.session.commit()

    db.session.rollback()

    persisted = db.session.get(
        Case,
        data["case_id"],
    )

    assert persisted.workflow_version_id is None
    assert persisted.current_stage_id is None

def test_case_cannot_reference_stage_from_other_version(
    case_workflow_data,
):

    data = case_workflow_data

    with pytest.raises(IntegrityError):

        db.session.execute(
            db.update(Case)
            .where(Case.case_id == data["case_id"])
            .values(
                workflow_version_id=data["version_1"],
                current_stage_id=data["stage_2"],
            )
        )

        db.session.commit()

    db.session.rollback()

    persisted = db.session.get(
        Case,
        data["case_id"],
    )

    assert persisted.workflow_version_id is None
    assert persisted.current_stage_id is None


@pytest.mark.parametrize(
    "invalid_field",
    ["workflow_version_id", "current_stage_id"],
)
def test_case_rejects_nonexistent_workflow_reference(
    case_workflow_data,
    invalid_field,
):

    data = case_workflow_data

    values = {
        "workflow_version_id": data["version_1"],
        "current_stage_id": data["stage_1"],
    }

    values[invalid_field] = 2_147_483_647

    with pytest.raises(IntegrityError):

        db.session.execute(
            db.update(Case)
            .where(Case.case_id == data["case_id"])
            .values(**values)
        )

        db.session.commit()

    db.session.rollback()

    persisted = db.session.get(
        Case,
        data["case_id"],
    )

    assert persisted.workflow_version_id is None
    assert persisted.current_stage_id is None
