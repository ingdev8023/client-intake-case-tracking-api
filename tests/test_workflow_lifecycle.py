
import pytest

from sqlalchemy.exc import IntegrityError

from app.services.workflow_configuration import (
    add_workflow_stage,
    add_workflow_transition,
)

from app.extensions.extensions import db
from app.models.models import (
    Workflow,
    WorkflowVersion,
    WorkflowStage,
    WorkflowTransition,
)

from app.services.workflow_validation import (
    WorkflowValidationError,
)

from app.services.workflow_lifecycle import (
    WorkflowLifecycleError,
    publish_workflow_version,
    retire_workflow_version,
)


@pytest.fixture()
def draft_version(app):

    workflow = Workflow(
        workflow_key="immigration",
        workflow_name="Immigration workflow",
    )

    db.session.add(workflow)
    db.session.flush()

    version = WorkflowVersion(
        workflow_id=workflow.workflow_id,
        version_number=1,
    )

    db.session.add(version)
    db.session.flush()

    version_id = version.workflow_version_id

    stages = {}

    for key, initial, terminal in [
        ("intake", True, False),
        ("review", False, False),
        ("edits", False, False),
        ("completed", False, True),
    ]:

        stage = WorkflowStage(
            workflow_version_id=version_id,
            stage_key=key,
            stage_name=key.title(),
            is_initial=initial,
            is_terminal=terminal,
        )

        db.session.add(stage)

        stages[key] = stage

    db.session.flush()

    for source, target in [
        ("intake", "review"),
        ("review", "edits"),
        ("edits", "review"),
        ("review", "completed"),
    ]:

        db.session.add(
            WorkflowTransition(
                workflow_version_id=version_id,
                from_stage_id=stages[source].stage_id,
                to_stage_id=stages[target].stage_id,
            )
        )

    db.session.commit()
    db.session.remove()

    return version_id

def test_publish_valid_workflow(draft_version):

    result = publish_workflow_version(draft_version)

    assert result == {
        "workflow_version_id": draft_version,
        "status": "published",
    }

    db.session.remove()

    persisted = db.session.get(
        WorkflowVersion,
        draft_version,
    )

    assert persisted.status == "published"


def test_retire_published_workflow(draft_version):

    publish_workflow_version(draft_version)

    result = retire_workflow_version(draft_version)

    assert result["status"] == "retired"

    db.session.remove()

    persisted = db.session.get(
        WorkflowVersion,
        draft_version,
    )

    assert persisted.status == "retired"

    assert db.session.query(
        WorkflowStage
    ).filter_by(
        workflow_version_id=draft_version,
    ).count() == 4

    assert db.session.query(
        WorkflowTransition
    ).filter_by(
        workflow_version_id=draft_version,
    ).count() == 4

@pytest.mark.parametrize(
    "invalid_configuration,error_code",
    [
        ("no_initial", "invalid_initial_stage_count"),
        ("no_terminal", "invalid_terminal_stage_count"),
        ("trapped_cycle", "stage_without_terminal_path"),
    ],
)
def test_invalid_graph_cannot_be_published(
    draft_version,
    invalid_configuration,
    error_code,
):

    if invalid_configuration == "no_initial":

        stage = db.session.scalars(
            db.select(WorkflowStage).where(
                WorkflowStage.workflow_version_id
                == draft_version,
                WorkflowStage.is_initial.is_(True),
            )
        ).one()

        stage.is_initial = False

    elif invalid_configuration == "no_terminal":

        stage = db.session.scalars(
            db.select(WorkflowStage).where(
                WorkflowStage.workflow_version_id
                == draft_version,
                WorkflowStage.is_terminal.is_(True),
            )
        ).one()

        stage.is_terminal = False

    else:

        terminal = db.session.scalars(
            db.select(WorkflowStage).where(
                WorkflowStage.workflow_version_id
                == draft_version,
                WorkflowStage.is_terminal.is_(True),
            )
        ).one()

        transition = db.session.scalars(
            db.select(WorkflowTransition).where(
                WorkflowTransition.workflow_version_id
                == draft_version,
                WorkflowTransition.to_stage_id
                == terminal.stage_id,
            )
        ).one()

        db.session.delete(transition)

        # Keep the terminal reachable from Intake,
        # while Review and Edits have no exit.

        intake = db.session.scalars(
            db.select(WorkflowStage).where(
                WorkflowStage.workflow_version_id
                == draft_version,
                WorkflowStage.is_initial.is_(True),
            )
        ).one()

        db.session.add(
            WorkflowTransition(
                workflow_version_id=draft_version,
                from_stage_id=intake.stage_id,
                to_stage_id=terminal.stage_id,
            )
        )

    db.session.commit()

    with pytest.raises(WorkflowValidationError) as exc:

        publish_workflow_version(draft_version)

    assert exc.value.code == error_code

    db.session.remove()

    persisted = db.session.get(
        WorkflowVersion,
        draft_version,
    )

    assert persisted.status == "draft"

@pytest.mark.parametrize(
    "current_status,operation",
    [
        ("published", publish_workflow_version),
        ("retired", publish_workflow_version),
        ("draft", retire_workflow_version),
        ("retired", retire_workflow_version),
    ],
)
def test_invalid_lifecycle_transition(
    draft_version,
    current_status,
    operation,
):

    version = db.session.get(
        WorkflowVersion,
        draft_version,
    )

    version.status = current_status

    db.session.commit()

    with pytest.raises(WorkflowLifecycleError) as exc:

        operation(draft_version)

    assert exc.value.code == (
        "invalid_lifecycle_transition"
    )

    db.session.remove()

    persisted = db.session.get(
        WorkflowVersion,
        draft_version,
    )

    assert persisted.status == current_status


@pytest.mark.parametrize(
    "operation",
    [
        publish_workflow_version,
        retire_workflow_version,
    ],
)
def test_nonexistent_workflow_version(
    app,
    operation,
):

    with pytest.raises(WorkflowLifecycleError) as exc:

        operation(999999)

    assert exc.value.code == "workflow_version_not_found"

def test_publication_failure_rolls_back(
    draft_version,
    monkeypatch,
):

    session = db.session()

    def failing_commit():

        session.flush()

        raise RuntimeError(
            "Simulated transaction failure"
        )

    with monkeypatch.context() as patch:

        patch.setattr(
            session,
            "commit",
            failing_commit,
        )

        with pytest.raises(
            RuntimeError,
            match="Simulated transaction failure",
        ):

            publish_workflow_version(draft_version)

    db.session.remove()

    persisted = db.session.get(
        WorkflowVersion,
        draft_version,
    )

    assert persisted.status == "draft"


def test_can_add_stage_to_draft(draft_version):

    result = add_workflow_stage(
        draft_version,
        stage_key="quality_control",
        stage_name="Quality control",
    )

    db.session.remove()

    stage = db.session.get(
        WorkflowStage,
        result["stage_id"],
    )

    assert stage is not None
    assert stage.workflow_version_id == draft_version
    assert stage.stage_key == "quality_control"
    assert stage.stage_name == "Quality control"
    assert stage.is_initial is False
    assert stage.is_terminal is False


def test_can_add_transition_to_draft(draft_version):

    stages = db.session.scalars(
        db.select(WorkflowStage).where(
            WorkflowStage.workflow_version_id
            == draft_version
        )
    ).all()

    stage_ids = {
        stage.stage_key: stage.stage_id
        for stage in stages
    }

    result = add_workflow_transition(
        draft_version,
        from_stage_id=stage_ids["intake"],
        to_stage_id=stage_ids["edits"],
    )

    db.session.remove()

    transition = db.session.get(
        WorkflowTransition,
        result["transition_id"],
    )

    assert transition is not None
    assert transition.workflow_version_id == draft_version
    assert transition.from_stage_id == stage_ids["intake"]
    assert transition.to_stage_id == stage_ids["edits"]


@pytest.mark.parametrize(
    "status",
    ["published", "retired"],
)
@pytest.mark.parametrize(
    "operation",
    ["add_stage", "add_transition"],
)
def test_non_draft_graph_cannot_be_modified(
    draft_version,
    status,
    operation,
):

    publish_workflow_version(draft_version)

    if status == "retired":

        retire_workflow_version(draft_version)

    stages = db.session.scalars(
        db.select(WorkflowStage).where(
            WorkflowStage.workflow_version_id
            == draft_version
        )
    ).all()

    stage_ids = {
        stage.stage_key: stage.stage_id
        for stage in stages
    }

    with pytest.raises(WorkflowLifecycleError) as exc:

        if operation == "add_stage":

            add_workflow_stage(
                draft_version,
                stage_key="qa",
                stage_name="Quality assurance",
            )

        else:

            add_workflow_transition(
                draft_version,
                from_stage_id=stage_ids["intake"],
                to_stage_id=stage_ids["edits"],
            )

    assert exc.value.code == (
        "workflow_version_not_editable"
    )

    assert not db.session().in_transaction()

    db.session.remove()

    version = db.session.get(
        WorkflowVersion,
        draft_version,
    )

    assert version.status == status

    assert db.session.query(
        WorkflowStage
    ).filter_by(
        workflow_version_id=draft_version,
    ).count() == 4

    assert db.session.query(
        WorkflowTransition
    ).filter_by(
        workflow_version_id=draft_version,
    ).count() == 4


@pytest.mark.parametrize(
    "operation",
    ["add_stage", "add_transition"],
)
def test_cannot_modify_nonexistent_version(
    app,
    operation,
):

    with pytest.raises(WorkflowLifecycleError) as exc:

        if operation == "add_stage":

            add_workflow_stage(
                999999,
                stage_key="intake",
                stage_name="Intake",
            )

        else:

            add_workflow_transition(
                999999,
                from_stage_id=1,
                to_stage_id=2,
            )

    assert exc.value.code == (
        "workflow_version_not_found"
    )

    assert not db.session().in_transaction()


def test_duplicate_stage_rolls_back(draft_version):

    with pytest.raises(IntegrityError):

        add_workflow_stage(
            draft_version,
            stage_key="intake",
            stage_name="Duplicate intake",
        )

    assert not db.session().in_transaction()

    assert db.session.query(
        WorkflowStage
    ).filter_by(
        workflow_version_id=draft_version,
    ).count() == 4

def test_incomplete_draft_can_be_saved_but_not_published(
    draft_version,
):

    add_workflow_stage(
        draft_version,
        stage_key="qa",
        stage_name="Quality assurance",
    )

    with pytest.raises(WorkflowValidationError) as exc:

        publish_workflow_version(draft_version)

    assert exc.value.code == "unreachable_stage"

    assert not db.session().in_transaction()

    db.session.remove()

    version = db.session.get(
        WorkflowVersion,
        draft_version,
    )

    assert version.status == "draft"

    assert db.session.query(
        WorkflowStage
    ).filter_by(
        workflow_version_id=draft_version,
    ).count() == 5

