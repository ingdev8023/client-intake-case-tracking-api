from app.extensions.extensions import db

from app.models.models import (
    WorkflowVersion,
    WorkflowStage,
    WorkflowTransition,
)

from app.services.workflow_validation import (
    validate_workflow_graph,
)

from app.services.workflow_audit import add_workflow_audit

class WorkflowLifecycleError(ValueError):

    def __init__(self, code: str):

        self.code = code

        super().__init__(code)

def lock_workflow_version(
    workflow_version_id: int,
) -> WorkflowVersion:

    with db.session.no_autoflush:

        version = db.session.scalars(
            db.select(WorkflowVersion)
            .where(
                WorkflowVersion.workflow_version_id
                == workflow_version_id
            )
            .with_for_update()
            .execution_options(
                populate_existing=True
            )
        ).one_or_none()

    if version is None:

        raise WorkflowLifecycleError(
            "workflow_version_not_found"
        )

    return version


def lock_editable_workflow_version(
    workflow_version_id: int,
) -> WorkflowVersion:

    version = lock_workflow_version(
        workflow_version_id
    )

    if version.status != "draft":

        raise WorkflowLifecycleError(
            "workflow_version_not_editable"
        )

    return version

def _validate_persisted_graph(
    workflow_version_id: int,
) -> None:

    stages = db.session.execute(
        db.select(
            WorkflowStage.stage_id,
            WorkflowStage.is_initial,
            WorkflowStage.is_terminal,
        ).where(
            WorkflowStage.workflow_version_id
            == workflow_version_id
        )
    ).all()

    transitions = db.session.execute(
        db.select(
            WorkflowTransition.from_stage_id,
            WorkflowTransition.to_stage_id,
        ).where(
            WorkflowTransition.workflow_version_id
            == workflow_version_id
        )
    ).all()

    stage_ids = {
        stage.stage_id
        for stage in stages
    }

    initial_stage_ids = {
        stage.stage_id
        for stage in stages
        if stage.is_initial
    }

    terminal_stage_ids = {
        stage.stage_id
        for stage in stages
        if stage.is_terminal
    }

    directed_edges = [
        (transition.from_stage_id,
         transition.to_stage_id)
        for transition in transitions
    ]

    validate_workflow_graph(
        stage_ids=stage_ids,
        initial_stage_ids=initial_stage_ids,
        terminal_stage_ids=terminal_stage_ids,
        transitions=directed_edges,
    )

def publish_workflow_version(
    workflow_version_id: int,
    *,
    user_id: int | None = None,
) -> dict:

    try:

        version = lock_workflow_version(
            workflow_version_id
        )

        if version.status != "draft":

            raise WorkflowLifecycleError(
                "invalid_lifecycle_transition"
            )

        _validate_persisted_graph(
            workflow_version_id
        )

        version.status = "published"

        result = {
            "workflow_version_id": version.workflow_version_id,
            "status": version.status,
        }

        if user_id is not None:

            add_workflow_audit(
                user_id=user_id,
                action="workflow_version_published",
                workflow_version_id=workflow_version_id,
            )

        db.session.commit()

        return result

    except Exception:

        db.session.rollback()

        raise

def retire_workflow_version(
    workflow_version_id: int,
    *,
    user_id: int | None = None,
) -> dict:

    try:

        version = lock_workflow_version(
            workflow_version_id
        )

        if version.status != "published":

            raise WorkflowLifecycleError(
                "invalid_lifecycle_transition"
            )

        version.status = "retired"

        result = {
            "workflow_version_id": version.workflow_version_id,
            "status": version.status,
        }

        if user_id is not None:

            add_workflow_audit(
                user_id=user_id,
                action="workflow_version_retired",
                workflow_version_id=workflow_version_id,
                )

        db.session.commit()

        return result

    except Exception:

        db.session.rollback()

        raise
