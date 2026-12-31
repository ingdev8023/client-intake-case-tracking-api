from app.extensions.extensions import db

from app.models.models import (
    WorkflowStage,
    WorkflowTransition,
)

from app.services.workflow_lifecycle import (
    lock_editable_workflow_version,
)

import re

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.models.models import Workflow, WorkflowVersion

from app.services.workflow_lifecycle import (
    WorkflowLifecycleError,
    publish_workflow_version,
    retire_workflow_version,
)

from app.services.workflow_validation import (
    WorkflowValidationError,
)

from sqlalchemy import and_
from app.models.models import User
from app.config.constants import USER_ROLES
from app.services.workflow_audit import add_workflow_audit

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


def create_workflow(payload, user_id):

    if (
        not isinstance(payload, dict)
        or set(payload) != {
            "workflow_key",
            "workflow_name",
        }
    ):

        return {"error": "invalid_workflow_input"}, 400

    key = payload["workflow_key"]
    name = payload["workflow_name"]

    if (
        not isinstance(key, str)
        or not isinstance(name, str)
        or re.fullmatch(r"[a-z][a-z0-9_]{0,79}", key) is None
        or key == "legacy_case_workflow"
        or not name.strip()
        or len(name.strip()) > 120
        or "\x00" in name
    ):

        return {"error": "invalid_workflow_input"}, 400

    try:

        workflow = Workflow(
            workflow_key=key,
            workflow_name=name.strip(),
        )

        db.session.add(workflow)
        db.session.flush()

        result = {
            "workflow_id": workflow.workflow_id,
            "workflow_key": workflow.workflow_key,
            "workflow_name": workflow.workflow_name,
        }

        add_workflow_audit(
            user_id=user_id,
            action="workflow_created",
            workflow_id=workflow.workflow_id,
        )

        db.session.commit()

        return result, 201

    except IntegrityError:

        db.session.rollback()

        existing = db.session.scalar(
            db.select(Workflow.workflow_id)
            .where(Workflow.workflow_key == key)
        )

        db.session.rollback()

        if existing is not None:

            return {"error": "workflow_key_exists"}, 409

        return {"error": "Database error"}, 500

    except SQLAlchemyError:

        db.session.rollback()

        return {"error": "Database error"}, 500

    except Exception:

        db.session.rollback()

        raise


def create_workflow_version(
    workflow_id,
    payload,
    user_id,
):

    if not isinstance(payload, dict) or payload:

        return {
            "error": "invalid_workflow_version_input"
        }, 400

    if (
        type(workflow_id) is not int
        or not 1 <= workflow_id <= 2_147_483_647
    ):

        return {"error": "workflow_not_found"}, 404

    try:

        workflow = db.session.scalar(
            db.select(Workflow)
            .where(
                Workflow.workflow_id == workflow_id
            )
            .with_for_update()
        )

        if workflow is None:

            db.session.rollback()

            return {"error": "workflow_not_found"}, 404

        latest_number = db.session.scalar(
            db.select(
                func.max(WorkflowVersion.version_number)
            )
            .where(
                WorkflowVersion.workflow_id == workflow_id
            )
        )

        next_number = (latest_number or 0) + 1

        version = WorkflowVersion(
            workflow_id=workflow_id,
            version_number=next_number,
            status="draft",
        )

        db.session.add(version)
        db.session.flush()

        result = {
            "workflow_version_id": (
                version.workflow_version_id
            ),
            "workflow_id": version.workflow_id,
            "version_number": version.version_number,
            "status": version.status,
        }

        add_workflow_audit(
            user_id=user_id,
            action="workflow_version_created",
            workflow_version_id=version.workflow_version_id,
        )

        db.session.commit()

        return result, 201

    except SQLAlchemyError:

        db.session.rollback()

        return {"error": "Database error"}, 500

    except Exception:

        db.session.rollback()

        raise

def _validate_graph_payload(payload):

    if (
        not isinstance(payload, dict)
        or set(payload) != {"stages", "transitions"}
    ):

        return False

    stages = payload["stages"]
    transitions = payload["transitions"]

    if (
        not isinstance(stages, list)
        or not isinstance(transitions, list)
    ):

        return False

    stage_keys = set()

    for stage in stages:

        if (
            not isinstance(stage, dict)
            or set(stage) != {
                "stage_key",
                "stage_name",
                "is_initial",
                "is_terminal",
            }
        ):

            return False

        key = stage["stage_key"]
        name = stage["stage_name"]
        initial = stage["is_initial"]
        terminal = stage["is_terminal"]

        if (
            not isinstance(key, str)
            or re.fullmatch(
                r"[a-z][a-z0-9_]{0,79}", key
            ) is None
            or not isinstance(name, str)
            or not name.strip()
            or len(name.strip()) > 120
            or "\x00" in name
            or type(initial) is not bool
            or type(terminal) is not bool
            or (initial and terminal)
        ):

            return False

        if key in stage_keys:

            return False

        stage_keys.add(key)

    seen_edges = set()

    for transition in transitions:

        if (
            not isinstance(transition, dict)
            or set(transition) != {
                "from_stage_key",
                "to_stage_key",
            }
        ):

            return False

        source = transition["from_stage_key"]
        target = transition["to_stage_key"]

        if (
            not isinstance(source, str)
            or not isinstance(target, str)
            or source not in stage_keys
            or target not in stage_keys
            or source == target
        ):

            return False

        edge = (source, target)

        if edge in seen_edges:

            return False

        seen_edges.add(edge)

    return True

def replace_workflow_graph(
    workflow_version_id,
    payload,
    user_id,
):

    if not _validate_graph_payload(payload):

        return {
            "error": "invalid_workflow_graph_input"
        }, 400

    if (
        type(workflow_version_id) is not int
        or not 1 <= workflow_version_id <= 2_147_483_647
    ):

        return {
            "error": "workflow_version_not_found"
        }, 404

    try:

        lock_editable_workflow_version(
            workflow_version_id
        )

        # Remove the existing draft configuration.

        db.session.execute(
            db.delete(WorkflowTransition)
            .where(
                WorkflowTransition.workflow_version_id
                == workflow_version_id
            )
        )

        db.session.execute(
            db.delete(WorkflowStage)
            .where(
                WorkflowStage.workflow_version_id
                == workflow_version_id
            )
        )

        # Create the replacement stages.

        stages_by_key = {}

        for item in payload["stages"]:

            stage = WorkflowStage(
                workflow_version_id=workflow_version_id,
                stage_key=item["stage_key"],
                stage_name=item["stage_name"].strip(),
                is_initial=item["is_initial"],
                is_terminal=item["is_terminal"],
            )

            db.session.add(stage)

            stages_by_key[stage.stage_key] = stage

        db.session.flush()

        # Resolve stage keys into database identifiers.

        for item in payload["transitions"]:

            source = stages_by_key[
                item["from_stage_key"]
            ]

            target = stages_by_key[
                item["to_stage_key"]
            ]

            transition = WorkflowTransition(
                workflow_version_id=workflow_version_id,
                from_stage_id=source.stage_id,
                to_stage_id=target.stage_id,
            )

            db.session.add(transition)

        db.session.flush()

        result = {
            "workflow_version_id": workflow_version_id,
            "status": "draft",
            "stage_count": len(payload["stages"]),
            "transition_count": len(
                payload["transitions"]
            ),
        }

        add_workflow_audit(
            user_id=user_id,
            action="workflow_graph_replaced",
            workflow_version_id=workflow_version_id,
        )

        db.session.commit()

        return result, 200

    except WorkflowLifecycleError as exc:

        db.session.rollback()

        status = (
            404
            if exc.code == "workflow_version_not_found"
            else 409
        )

        return {"error": exc.code}, status

    except SQLAlchemyError:

        db.session.rollback()

        return {"error": "Database error"}, 500

    except Exception:

        db.session.rollback()

        raise

def change_workflow_lifecycle(
    workflow_version_id,
    payload,
    operation,
    user_id,
):

    if not isinstance(payload, dict) or payload:

        return {
            "error": "invalid_workflow_lifecycle_input"
        }, 400

    if (
        type(workflow_version_id) is not int
        or not 1 <= workflow_version_id <= 2_147_483_647
    ):

        return {
            "error": "workflow_version_not_found"
        }, 404

    try:

        result = operation(
            workflow_version_id,
            user_id=user_id,
            )

        return result, 200

    except WorkflowLifecycleError as exc:

        status = (
            404
            if exc.code == "workflow_version_not_found"
            else 409
        )

        return {"error": exc.code}, status

    except WorkflowValidationError as exc:

        return {"error": exc.code}, 409

    except SQLAlchemyError:

        return {"error": "Database error"}, 500

def get_workflow_catalog(user_id):

    user = db.session.get(User, user_id)

    is_admin = user.user_role == USER_ROLES["ADMIN"]

    if not is_admin and user.user_role != USER_ROLES["STAFF"]:
        return {"error": "workflow_configuration_forbidden"}, 403

    statement = (
        db.select(Workflow, WorkflowVersion)
        .outerjoin(
            WorkflowVersion,
            WorkflowVersion.workflow_id == Workflow.workflow_id,
        )
        .order_by(
            Workflow.workflow_id,
            WorkflowVersion.version_number,
        )
    )

    if not is_admin:

        statement = statement.where(
            WorkflowVersion.status == "published"
        )

    rows = db.session.execute(statement).all()

    workflows = {}

    for workflow, version in rows:

        if workflow.workflow_id not in workflows:

            workflows[workflow.workflow_id] = {
                "workflow_id": workflow.workflow_id,
                "workflow_key": workflow.workflow_key,
                "workflow_name": workflow.workflow_name,
                "versions": [],
            }

        if version is not None:

            workflows[workflow.workflow_id]["versions"].append({
                "workflow_version_id": version.workflow_version_id,
                "version_number": version.version_number,
                "status": version.status,
            })

    return {"workflows": list(workflows.values())}, 200

def get_workflow_graph(version_id, user_id):

    if not 1 <= version_id <= 2_147_483_647:
        return {"error": "workflow_version_not_found"}, 404

    user = db.session.get(User, user_id)

    is_admin = user.user_role == USER_ROLES["ADMIN"]

    if not is_admin and user.user_role != USER_ROLES["STAFF"]:
        return {"error": "workflow_configuration_forbidden"}, 403

    statement = (
        db.select(
            WorkflowVersion,
            WorkflowStage,
            WorkflowTransition,
        )
        .select_from(WorkflowVersion)
        .outerjoin(
            WorkflowStage,
            WorkflowStage.workflow_version_id
            == WorkflowVersion.workflow_version_id,
        )
        .outerjoin(
            WorkflowTransition,
            and_(
                WorkflowTransition.workflow_version_id
                == WorkflowStage.workflow_version_id,
                WorkflowTransition.from_stage_id
                == WorkflowStage.stage_id,
            ),
        )
        .where(
            WorkflowVersion.workflow_version_id == version_id
        )
        .order_by(
            WorkflowStage.stage_id,
            WorkflowTransition.transition_id,
        )
    )

    if not is_admin:

        statement = statement.where(
            WorkflowVersion.status == "published"
        )

    rows = db.session.execute(statement).all()

    if not rows:

        return {"error": "workflow_version_not_found"}, 404

    version = rows[0][0]

    stages = {}
    transitions = []

    for _, stage, transition in rows:

        if stage is not None:

            stages[stage.stage_id] = {
                "stage_id": stage.stage_id,
                "stage_key": stage.stage_key,
                "stage_name": stage.stage_name,
                "is_initial": stage.is_initial,
                "is_terminal": stage.is_terminal,
            }

        if transition is not None:

            transitions.append(transition)

    return {
        "workflow_version_id": version_id,
        "status": version.status,
        "stages": list(stages.values()),
        "transitions": [
            {
                "transition_id": t.transition_id,
                "from_stage_id": t.from_stage_id,
                "to_stage_id": t.to_stage_id,
                "from_stage_key": stages[
                    t.from_stage_id
                ]["stage_key"],
                "to_stage_key": stages[
                    t.to_stage_id
                ]["stage_key"],
            }
            for t in transitions
        ],
    }, 200
