import pytest

from sqlalchemy.exc import IntegrityError

from app.extensions.extensions import db
from app.models import models


def create_workflow(
    key="immigration",
    name="Immigration workflow",
):
    workflow = models.Workflow(
        workflow_key=key,
        workflow_name=name,
    )

    db.session.add(workflow)
    db.session.flush()

    return workflow


def create_version(workflow, number=1, **kwargs):

    version = models.WorkflowVersion(
        workflow_id=workflow.workflow_id,
        version_number=number,
        **kwargs,
    )

    db.session.add(version)

    return version


def test_workflow_can_be_persisted(app):

    workflow = create_workflow()

    db.session.commit()

    workflow_id = workflow.workflow_id

    db.session.remove()

    persisted = db.session.get(
        models.Workflow,
        workflow_id,
    )

    assert persisted is not None
    assert persisted.workflow_key == "immigration"
    assert persisted.workflow_name == "Immigration workflow"
    assert persisted.created_at is not None


def test_workflow_key_must_be_unique(app):

    create_workflow()
    db.session.commit()

    duplicate = models.Workflow(
        workflow_key="immigration",
        workflow_name="Another workflow",
    )

    db.session.add(duplicate)

    with pytest.raises(IntegrityError):
        db.session.commit()

    db.session.rollback()


def test_new_workflow_version_defaults_to_draft(app):

    workflow = create_workflow()
    version = create_version(workflow)

    db.session.commit()

    assert version.workflow_version_id is not None
    assert version.workflow_id == workflow.workflow_id
    assert version.version_number == 1
    assert version.status == "draft"
    assert version.created_at is not None


def test_workflow_can_have_multiple_versions(app):

    workflow = create_workflow()

    create_version(workflow, number=1)
    create_version(workflow, number=2)

    db.session.commit()

    versions = db.session.scalars(
        db.select(models.WorkflowVersion)
        .where(
            models.WorkflowVersion.workflow_id
            == workflow.workflow_id
        )
        .order_by(models.WorkflowVersion.version_number)
    ).all()

    assert [
        version.version_number
        for version in versions
    ] == [1, 2]


def test_different_workflows_can_share_version_number(app):

    first = create_workflow()

    second = create_workflow(
        key="software_delivery",
        name="Software delivery",
    )

    create_version(first, number=1)
    create_version(second, number=1)

    db.session.commit()

    assert db.session.query(
        models.WorkflowVersion
    ).count() == 2


def test_duplicate_version_for_same_workflow_is_rejected(app):

    workflow = create_workflow()

    create_version(workflow, number=1)

    db.session.commit()

    create_version(workflow, number=1)

    with pytest.raises(IntegrityError):
        db.session.commit()

    db.session.rollback()


@pytest.mark.parametrize("number", [0, -1])
def test_version_number_must_be_positive(app, number):

    workflow = create_workflow()

    create_version(workflow, number=number)

    with pytest.raises(IntegrityError):
        db.session.commit()

    db.session.rollback()


def test_invalid_workflow_status_is_rejected(app):

    workflow = create_workflow()

    create_version(
        workflow,
        status="unknown",
    )

    with pytest.raises(IntegrityError):
        db.session.commit()

    db.session.rollback()