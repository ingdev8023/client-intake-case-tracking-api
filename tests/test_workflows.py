import pytest

from sqlalchemy.exc import IntegrityError
from sqlalchemy import text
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

@pytest.fixture()
def workflow_graph_app(app):

    db.session.execute(
        text("PRAGMA foreign_keys = ON")
    )

    enabled = db.session.execute(
        text("PRAGMA foreign_keys")
    ).scalar_one()

    assert enabled == 1

    yield app


def create_graph_version(number=1):

    workflow = create_workflow()
    version = create_version(
        workflow,
        number=number,
    )

    db.session.flush()

    return version


def create_stage(version, key, name):

    stage = models.WorkflowStage(
        workflow_version_id=version.workflow_version_id,
        stage_key=key,
        stage_name=name,
    )

    db.session.add(stage)

    return stage


def create_transition(version, source, target):

    transition = models.WorkflowTransition(
        workflow_version_id=version.workflow_version_id,
        from_stage_id=source.stage_id,
        to_stage_id=target.stage_id,
    )

    db.session.add(transition)

    return transition

def test_workflow_stage_can_be_persisted(
    workflow_graph_app,
):

    version = create_graph_version()

    stage = create_stage(
        version,
        "intake",
        "Client intake",
    )

    db.session.commit()

    stage_id = stage.stage_id

    db.session.remove()

    persisted = db.session.get(
        models.WorkflowStage,
        stage_id,
    )

    assert persisted is not None
    assert persisted.stage_key == "intake"
    assert persisted.stage_name == "Client intake"


def test_stage_key_is_unique_within_version(
    workflow_graph_app,
):

    version = create_graph_version()

    create_stage(version, "intake", "Intake")

    db.session.commit()

    create_stage(
        version,
        "intake",
        "Another intake",
    )

    with pytest.raises(IntegrityError):
        db.session.commit()

    db.session.rollback()


def test_different_versions_can_share_stage_key(
    workflow_graph_app,
):

    first = create_graph_version()

    second = create_version(
        db.session.get(
            models.Workflow,
            first.workflow_id,
        ),
        number=2,
    )

    db.session.flush()

    create_stage(first, "intake", "Original intake")
    create_stage(second, "intake", "Updated intake")

    db.session.commit()

    assert db.session.query(
        models.WorkflowStage
    ).count() == 2

def test_workflow_transition_can_be_persisted(
    workflow_graph_app,
):

    version = create_graph_version()

    source = create_stage(version, "intake", "Intake")
    target = create_stage(version, "review", "Review")

    db.session.flush()

    transition = create_transition(
        version,
        source,
        target,
    )

    db.session.commit()

    assert transition.transition_id is not None
    assert transition.from_stage_id == source.stage_id
    assert transition.to_stage_id == target.stage_id


def test_reverse_transition_is_allowed(
    workflow_graph_app,
):

    version = create_graph_version()

    review = create_stage(version, "review", "Review")
    edits = create_stage(version, "edits", "Edits")

    db.session.flush()

    create_transition(version, review, edits)
    create_transition(version, edits, review)

    db.session.commit()

    assert db.session.query(
        models.WorkflowTransition
    ).count() == 2


def test_duplicate_transition_is_rejected(
    workflow_graph_app,
):

    version = create_graph_version()

    source = create_stage(version, "intake", "Intake")
    target = create_stage(version, "review", "Review")

    db.session.flush()

    create_transition(version, source, target)

    db.session.commit()

    create_transition(version, source, target)

    with pytest.raises(IntegrityError):
        db.session.commit()

    db.session.rollback()


def test_self_transition_is_rejected(
    workflow_graph_app,
):

    version = create_graph_version()

    stage = create_stage(version, "intake", "Intake")

    db.session.flush()

    create_transition(version, stage, stage)

    with pytest.raises(IntegrityError):
        db.session.commit()

    db.session.rollback()

@pytest.mark.parametrize(
    "invalid_endpoint",
    ["source", "target"],
)
def test_cross_version_transition_is_rejected(
    workflow_graph_app,
    invalid_endpoint,
):

    first = create_graph_version()

    second = create_version(
        db.session.get(
            models.Workflow,
            first.workflow_id,
        ),
        number=2,
    )

    db.session.flush()

    source = create_stage(first, "intake", "Intake")
    target = create_stage(first, "review", "Review")

    foreign_stage = create_stage(
        second,
        "intake",
        "Other version intake",
    )

    db.session.commit()

    if invalid_endpoint == "source":
        source = foreign_stage
    else:
        target = foreign_stage

    create_transition(first, source, target)

    with pytest.raises(IntegrityError):
        db.session.commit()

    db.session.rollback()

    assert db.session.query(
        models.WorkflowTransition
    ).count() == 0

    assert db.session.query(
        models.WorkflowStage
    ).count() == 3

def test_stage_markers_default_to_false(
    workflow_graph_app,
):

    version = create_graph_version()

    stage = create_stage(
        version,
        "review",
        "Review",
    )

    db.session.commit()

    stage_id = stage.stage_id

    db.session.remove()

    persisted = db.session.get(
        models.WorkflowStage,
        stage_id,
    )

    assert persisted.is_initial is False
    assert persisted.is_terminal is False


def test_initial_and_terminal_markers_persist(
    workflow_graph_app,
):

    version = create_graph_version()

    initial = models.WorkflowStage(
        workflow_version_id=version.workflow_version_id,
        stage_key="intake",
        stage_name="Intake",
        is_initial=True,
    )

    terminal = models.WorkflowStage(
        workflow_version_id=version.workflow_version_id,
        stage_key="completed",
        stage_name="Completed",
        is_terminal=True,
    )

    db.session.add_all([initial, terminal])
    db.session.commit()

    initial_id = initial.stage_id
    terminal_id = terminal.stage_id

    db.session.remove()

    initial = db.session.get(
        models.WorkflowStage,
        initial_id,
    )

    terminal = db.session.get(
        models.WorkflowStage,
        terminal_id,
    )

    assert initial.is_initial is True
    assert initial.is_terminal is False

    assert terminal.is_initial is False
    assert terminal.is_terminal is True


def test_stage_cannot_be_initial_and_terminal(
    workflow_graph_app,
):

    version = create_graph_version()

    stage = models.WorkflowStage(
        workflow_version_id=version.workflow_version_id,
        stage_key="single_stage",
        stage_name="Single stage",
        is_initial=True,
        is_terminal=True,
    )

    db.session.add(stage)

    with pytest.raises(IntegrityError):
        db.session.commit()

    db.session.rollback()


def test_draft_allows_multiple_stage_markers(
    workflow_graph_app,
):

    version = create_graph_version()

    stages = [
        models.WorkflowStage(
            workflow_version_id=version.workflow_version_id,
            stage_key=key,
            stage_name=key,
            is_initial=initial,
            is_terminal=terminal,
        )
        for key, initial, terminal in [
            ("intake_a", True, False),
            ("intake_b", True, False),
            ("completed_a", False, True),
            ("completed_b", False, True),
        ]
    ]

    db.session.add_all(stages)
    db.session.commit()

    assert version.status == "draft"

    assert db.session.query(
        models.WorkflowStage
    ).filter_by(
        workflow_version_id=version.workflow_version_id,
        is_initial=True,
    ).count() == 2

    assert db.session.query(
        models.WorkflowStage
    ).filter_by(
        workflow_version_id=version.workflow_version_id,
        is_terminal=True,
    ).count() == 2


@pytest.mark.parametrize(
    "field",
    ["is_initial", "is_terminal"],
)
def test_stage_markers_cannot_be_null(
    workflow_graph_app,
    field,
):

    version = create_graph_version()

    stage = create_stage(
        version,
        "review",
        "Review",
    )

    db.session.commit()

    stage_id = stage.stage_id

    statement = (
        db.update(models.WorkflowStage)
        .where(
            models.WorkflowStage.stage_id == stage_id
        )
        .values(**{field: None})
    )

    with pytest.raises(IntegrityError):
        db.session.execute(statement)
        db.session.commit()

    db.session.rollback()
