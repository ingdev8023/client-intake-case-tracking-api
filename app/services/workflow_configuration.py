from app.extensions.extensions import db

from app.models.models import (
    WorkflowStage,
    WorkflowTransition,
)

from app.services.workflow_lifecycle import (
    lock_editable_workflow_version,
)


def add_workflow_stage(
    workflow_version_id: int,
    *,
    stage_key: str,
    stage_name: str,
    is_initial: bool = False,
    is_terminal: bool = False,
) -> dict:

    try:

        lock_editable_workflow_version(
            workflow_version_id
        )

        stage = WorkflowStage(
            workflow_version_id=workflow_version_id,
            stage_key=stage_key,
            stage_name=stage_name,
            is_initial=is_initial,
            is_terminal=is_terminal,
        )

        db.session.add(stage)
        db.session.flush()

        result = {
            "stage_id": stage.stage_id,
            "workflow_version_id": stage.workflow_version_id,
            "stage_key": stage.stage_key,
            "stage_name": stage.stage_name,
            "is_initial": stage.is_initial,
            "is_terminal": stage.is_terminal,
        }

        db.session.commit()

        return result

    except Exception:

        db.session.rollback()

        raise




def add_workflow_transition(
    workflow_version_id: int,
    *,
    from_stage_id: int,
    to_stage_id: int,
) -> dict:

    try:

        lock_editable_workflow_version(
            workflow_version_id
        )

        transition = WorkflowTransition(
            workflow_version_id=workflow_version_id,
            from_stage_id=from_stage_id,
            to_stage_id=to_stage_id,
        )

        db.session.add(transition)
        db.session.flush()

        result = {
            "transition_id": transition.transition_id,
            "workflow_version_id": (
                transition.workflow_version_id
            ),
            "from_stage_id": transition.from_stage_id,
            "to_stage_id": transition.to_stage_id,
        }

        db.session.commit()

        return result

    except Exception:

        db.session.rollback()

        raise
