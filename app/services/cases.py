from app.models.models import Case, Client, User, WorkflowStage, CaseStageHistory, WorkflowTransition, WorkflowVersion
from app.extensions.extensions import db
from app.config.constants import ALLOWED_STAGE_TRANSITIONS, AUDIT_ACTIONS, ALLOWED_CASE_TYPES, CASE_USERS_ACTIONS, USER_ROLES
from app.services.audit_log import add_log
from app.services.notifications import create_notification
from sqlalchemy.exc import SQLAlchemyError
from app.extensions.extensions import db, bcrypt, jwt_required, JWTManager,get_jwt_identity
from flask import jsonify
from sqlalchemy.exc import IntegrityError
from sqlalchemy import select, and_, or_, text, func
from sqlalchemy.orm import selectinload
from datetime import datetime, date, timezone
from math import ceil
from app.services.workflow_lifecycle import (
    WorkflowLifecycleError,
    lock_workflow_version,
)

def _resolve_initial_workflow_stage(
    workflow_version_id: int,
) -> tuple[int, str]:

    version = lock_workflow_version(
        workflow_version_id
    )

    if version.status != "published":

        raise WorkflowLifecycleError(
            "workflow_version_not_published"
        )

    stages = db.session.execute(
        db.select(
            WorkflowStage.stage_id,
            WorkflowStage.stage_key,
        )
        .where(
            WorkflowStage.workflow_version_id
            == workflow_version_id,
            WorkflowStage.is_initial.is_(True),
        )
        .limit(2)
    ).all()

    if len(stages) != 1:

        raise WorkflowLifecycleError(
            "invalid_initial_stage_count"
        )

    initial_stage = stages[0]

    return (
        initial_stage.stage_id,
        initial_stage.stage_key,
    )


def add_case(case_data, user_id):

    workflow_managed = (
        "workflow_version_id" in case_data
    )

    workflow_version_id = None
    current_stage_id = None

    if workflow_managed:

        workflow_version_id = case_data[
            "workflow_version_id"
        ]

        if (
            type(workflow_version_id) is not int
            or not 1 <= workflow_version_id <= 2_147_483_647
        ):

            return {
                "error": "invalid_workflow_version_id"
            }, 400

    if (
        "current_stage_id" in case_data
        or (
            workflow_managed
            and "case_stage" in case_data
        )
    ):

        return {
            "error": "workflow_stage_is_server_managed"
        }, 400

    required_fields = [
        "case_type",
        "case_status",
        "client_id",
        "assigned_user_ids",
    ]

    if not workflow_managed:

        required_fields.insert(2, "case_stage")

    for field in required_fields:

        if not case_data.get(field):

            return {
                "error": f"{field} is required"
            }, 400

    try:

        acting_user = db.session.get(
            User,
            user_id,
        )

        if acting_user is None:

            db.session.rollback()

            return {"error": "User not found"}, 404

        if not acting_user.is_active:

            db.session.rollback()

            return {"error": "User not active"}, 403

        client = db.session.get(
            Client,
            case_data["client_id"],
        )

        if client is None:

            db.session.rollback()

            return {
                "error": "Client does not exist"
            }, 404

        users = User.query.filter(
            User.user_id.in_(
                case_data["assigned_user_ids"]
            ),
            User.is_active.is_(True),
        ).all()

        if len(users) != len(
            case_data["assigned_user_ids"]
        ):

            db.session.rollback()

            return {
                "error": (
                    "One or more users do not exist "
                    "or are inactive"
                )
            }, 404

        case_stage = case_data.get("case_stage")

        if workflow_managed:

            (
                current_stage_id,
                case_stage,
            ) = _resolve_initial_workflow_stage(
                workflow_version_id
            )

        case_to_add = Case(
            case_type=case_data.get("case_type"),
            case_status=case_data.get("case_status"),
            case_stage=case_stage,
            client_id=case_data.get("client_id"),
            workflow_version_id=workflow_version_id,
            current_stage_id=current_stage_id,
        )

        case_to_add.assigned_users.extend(users)

        db.session.add(case_to_add)
        db.session.flush()

        for assigned_user in users:

            create_notification(
                recipient_id=assigned_user.user_id,
                actor_id=acting_user.user_id,
                event_type="case_assigned",
                case_id=case_to_add.case_id,
            )


        if workflow_managed:

            history = CaseStageHistory(
                case_id=case_to_add.case_id,
                workflow_version_id=workflow_version_id,
                from_stage_id=None,
                to_stage_id=current_stage_id,
                changed_by=acting_user.user_id,
            )

            db.session.add(history)

        result = case_to_add.serialize()

        db.session.commit()

        return result, 201

    except WorkflowLifecycleError as exc:

        db.session.rollback()

        if exc.code == "workflow_version_not_found":

            return {"error": exc.code}, 404

        if exc.code in (
            "workflow_version_not_published",
            "invalid_initial_stage_count",
        ):

            return {"error": exc.code}, 409

        raise

    except SQLAlchemyError:

        db.session.rollback()

        return {"error": "Database error"}, 500

    except Exception:

        db.session.rollback()

        raise


"""
def add_case(case_data, user_id):

    required_fields = [
        "case_type",
        "case_status",
        "case_stage",
        "client_id",
        "assigned_user_ids",
    ]

    for field in required_fields:
        if not case_data.get(field):
            return {"error": f"{field} is required"}, 400

    try:
        acting_user = db.session.get(User, user_id)

        if acting_user is None:
            return {"error": "User not found"}, 404

        if not acting_user.is_active:
            return {"error": "User not active"}, 403

        client = db.session.get(
            Client,
            case_data["client_id"],
        )

        if client is None:
            return {"error": "Client does not exist"}, 404

        users = User.query.filter(
            User.user_id.in_(
                case_data["assigned_user_ids"]
            ),
            User.is_active.is_(True),
        ).all()

        if len(users) != len(
            case_data["assigned_user_ids"]
        ):
            return {
                "error": "One or more users do not exist or are inactive"
            }, 404

        case_to_add = Case(
            case_type=case_data.get("case_type"),
            case_status=case_data.get("case_status"),
            case_stage=case_data.get("case_stage"),
            client_id=case_data.get("client_id"),
        )

        case_to_add.assigned_users.extend(users)

        db.session.add(case_to_add)
        db.session.flush()

        for assigned_user in users:

            create_notification(
                recipient_id=assigned_user.user_id,
                actor_id=acting_user.user_id,
                event_type="case_assigned",
                case_id=case_to_add.case_id,
            )

        result = case_to_add.serialize()

        db.session.commit()

        return result, 201

    except SQLAlchemyError:

        db.session.rollback()

        return {"error": "Database error"}, 500

    except Exception:

        db.session.rollback()
        raise
"""


def _parse_workflow_filter_id(value) -> int:

    if isinstance(value, str):

        if not value.isascii() or not value.isdecimal():

            raise ValueError("Invalid identifier")

        value = int(value)

    if (
        type(value) is not int
        or not 1 <= value <= 2_147_483_647
    ):

        raise ValueError("Invalid identifier")

    return value


def get_cases(filters=None): 
    filters = filters or {}
    try:
        page = int(filters.pop("page", 1))
        limit = int(filters.pop("limit", 10))

        if page < 1:
            return {"error": "page must be greater than 0"}, 400

        if limit < 1:
           return {"error": "limit must be greater than 0"}, 400

        if limit > 100:
            return {"error": "limit cannot exceed 100"}, 400
    except ValueError:
        return {"error": "page and limit must be integers"}, 400

    query = select(Case)

    allowed_filters = {
        "case_status": Case.case_status,
        "case_stage": Case.case_stage,
        "case_type": Case.case_type,
        "client_id": Case.client_id,
        "created_after": Case.created_at,
        "created_before":Case.created_at,
        "workflow_version_id": Case.workflow_version_id,
        "current_stage_id": Case.current_stage_id,
    }

    conditions = []

    for key, value in filters.items():
        column = allowed_filters.get(key)

        if column is None:
            return {"error": f"Invalid filter: {key}"}, 400
        
        if key == "created_after":
            try:
                date_value = datetime.fromisoformat(value)
            except ValueError:
                return {"error": "Invalid date format. Use YYYY-MM-DD"}, 400

            conditions.append(column > date_value)
        
        elif key == "created_before":

            try:

                date_value = datetime.fromisoformat(value)

            except ValueError:

                return {
                    "error": "Invalid date format. Use YYYY-MM-DD"
                }, 400

            conditions.append(column < date_value)

        elif key in (
            "workflow_version_id",
            "current_stage_id",
        ):

            try:

                identifier = _parse_workflow_filter_id(
                    value
                )

            except ValueError:

                return {
                    "error": f"invalid_{key}"
                }, 400

            conditions.append(
                column == identifier
            )

        else:

            conditions.append(column == value)


    conditions.append(Case.is_deleted.is_(False))

    if conditions:
        query = query.where(and_(*conditions))

    #pagination
    
    count_query = select(func.count()).select_from(Case).where(and_(*conditions))
    total_items = db.session.scalar(count_query)

    paginated_query = (
    query
    .order_by(
    Case.created_at.desc(),
    Case.case_id.desc(),
)
    .limit(limit)
    .offset((page - 1) * limit)
    .options(
        selectinload(Case.client),
        selectinload(Case.assigned_users),
        )
    )

    cases = db.session.scalars(paginated_query).all()

    return jsonify({
        "items": [case.serialize() for case in cases],
        "pagination": {
            "page": page,
            "limit": limit,
            "total_items": total_items,
            "total_pages": ceil(total_items / limit) if limit else 0
        }
    }), 200


def get_case(case_id):

    latest_history = (
        select(CaseStageHistory.history_id)
        .where(
            CaseStageHistory.case_id == Case.case_id
        )
        .order_by(
            CaseStageHistory.history_id.desc()
        )
        .limit(1)
        .correlate(Case)
        .scalar_subquery()
    )

    row = db.session.execute(
        select(
            Case,
            latest_history.label("latest_history_id"),
        )
        .where(Case.case_id == case_id)
        .execution_options(populate_existing=True)
    ).one_or_none()

    if row is None:

        return jsonify({
            "error": "Case not found"
        }), 404

    case, latest_history_id = row

    if case.is_deleted:

        return jsonify({
            "error": "Case not found"
        }), 404

    result = case.serialize()

    result["latest_history_id"] = latest_history_id

    return result, 200


""" def edit_case(case_id, case_data, user_id):
    case = db.session.get(Case, case_id)
    user = db.session.get(User, user_id)

    if case is None or case.is_deleted:
        return jsonify({"error": "Case not found"}), 404
    if user is None:
        return jsonify({"error": "User not found"}), 404
    if not user.is_active:
        return jsonify({"error": "User not active"}), 403
    if not case_data:
        return jsonify({"error": "No data to update"}), 400
    
    allowed_edits = {
        "case_status",
        "case_stage",
        "case_type",
        "client_id",
        "assigned_users_ids"
    }   
    
    try:
        for key, value in case_data.items():
            if key not in allowed_edits:
                return {"error": f"Invalid field: {key}"}, 400
            if key == "assigned_user_ids":
                if not isinstance(value, list):
                    return {"error": "assigned_user_ids must be a list"}, 400

                users = User.query.filter(User.user_id.in_(value)).all()

                if len(users) != len(value):
                    return {"error": "One or more users do not exist"}, 404

                case.assigned_users = users
            if key == "case_stage":               
                allowed_next_stages = ALLOWED_STAGE_TRANSITIONS.get(case.case_stage)

                if allowed_next_stages is None:
                    return {"error": "Current case stage is invalid"}, 500

                if value not in ALLOWED_STAGE_TRANSITIONS:
                    return {"error": f"Invalid case_stage: {value}"}, 400

                if value not in allowed_next_stages:
                    return {"error": f"Invalid stage transition: {case.case_stage} → {value}"}, 400
                
                case.case_stage = value                    
                
            else:                
                setattr(case, key, value)
                case.updated_by = user.user_id

            db.session.commit()

        return case.serialize(), 200

    except IntegrityError:
        db.session.rollback()
        return {"error": "Database error"}, 500  """ 
    
def edit_case_stage(new_stage, case_id, user_id):
    
    user = db.session.get(User, user_id)
    if user is None:
            return jsonify({"error": "User not found"}), 404
    if not user.is_active:
            return jsonify({"error": "User not active"}), 403
    if not new_stage:
            return jsonify({"error": "No stage to update"}), 400

    case = db.session.scalar(
        select(Case)
        .where(Case.case_id == case_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )

    if case is None or case.is_deleted:
        db.session.rollback()
        return jsonify({"error": "Case not found"}), 404
    
    
    try:  
        if case.workflow_version_id is not None:

            db.session.rollback()

            return {
                "error": "workflow_stage_transition_required"
            }, 409
        
        allowed_next_stages = ALLOWED_STAGE_TRANSITIONS.get(case.case_stage)

        if allowed_next_stages is None:
                    db.session.rollback()
                    return {"error": "Current case stage is invalid"}, 500

        if new_stage not in ALLOWED_STAGE_TRANSITIONS:
                    db.session.rollback()
                    return {"error": f"Invalid case_stage: {new_stage}"}, 400

        if new_stage not in allowed_next_stages:
                    db.session.rollback()
                    return {"error": f"Invalid stage transition: {case.case_stage} → {new_stage}"}, 400

        log = {
            "case_id": case_id,
            "user_id": user_id,
            "action": AUDIT_ACTIONS.get("CASE_STAGE_CHANGED"),
            "old_value": case.case_stage,
            "new_value": new_stage,
        }


        add_log(log)

        case.case_stage = new_stage
        case.updated_by = user.user_id

        db.session.commit()

        return case.serialize(), 200

    except IntegrityError:
        db.session.rollback()
        return {"error": "Database error"}, 500  

def _is_valid_transition_id(value):

    return (
        type(value) is int
        and 1 <= value <= 2_147_483_647
    )

def transition_case_stage(
    case_id,
    user_id,
    expected_stage_id,
    expected_history_id,
    to_stage_id,
):

    identifiers = (
        case_id,
        user_id,
        expected_stage_id,
        to_stage_id,
    )

    if not all(
        _is_valid_transition_id(value)
        for value in identifiers
    ):

        return {
            "error": "invalid_transition_input"
        }, 400

    if (
        expected_history_id is not None
        and not _is_valid_transition_id(
            expected_history_id
        )
    ):

        return {
            "error": "invalid_transition_input"
        }, 400

    def reject(error, status):

        db.session.rollback()

        return {"error": error}, status

    try:

        actor = db.session.get(
            User,
            user_id,
            populate_existing=True,
        )

        if actor is None:

            return reject("user_not_found", 404)

        if not actor.is_active:

            return reject("user_not_active", 403)

        case = db.session.scalar(
            select(Case)
            .where(Case.case_id == case_id)
            .with_for_update()
            .execution_options(
                populate_existing=True
            )
        )

        if case is None or case.is_deleted:

            return reject("case_not_found", 404)

        # Authorization

        if actor.user_role != USER_ROLES["ADMIN"]:

            db.session.expire(
                case,
                ["assigned_users"],
            )

            assigned_ids = {
                user.user_id
                for user in case.assigned_users
            }

            if (
                actor.user_role != USER_ROLES["STAFF"]
                or actor.user_id not in assigned_ids
            ):

                return reject(
                    "case_transition_forbidden",
                    403,
                )

        # Workflow eligibility

        if (
            case.workflow_version_id is None
            or case.current_stage_id is None
        ):

            return reject(
                "case_workflow_not_assigned",
                409,
            )

        version_id = case.workflow_version_id

        version_status = db.session.scalar(
            select(WorkflowVersion.status)
            .where(
                WorkflowVersion.workflow_version_id
                == version_id
            )
        )

        if version_status not in (
            "published",
            "retired",
        ):

            return reject(
                "workflow_version_not_executable",
                409,
            )

        # Concurrency preconditions

        latest_history_id = db.session.scalar(
            select(CaseStageHistory.history_id)
            .where(
                CaseStageHistory.case_id == case_id
            )
            .order_by(
                CaseStageHistory.history_id.desc()
            )
            .limit(1)
        )

        if (
            case.current_stage_id != expected_stage_id
            or latest_history_id != expected_history_id
        ):

            return reject("stale_case_stage", 409)

        # Validate current stage representation

        source_key = db.session.scalar(
            select(WorkflowStage.stage_key)
            .where(
                WorkflowStage.workflow_version_id
                == version_id,
                WorkflowStage.stage_id
                == case.current_stage_id,
            )
        )

        if (
            source_key is None
            or source_key != case.case_stage
        ):

            return reject(
                "case_stage_inconsistent",
                409,
            )

        # Validate configured transition

        target_key = db.session.scalar(
            select(WorkflowStage.stage_key)
            .join(
                WorkflowTransition,
                and_(
                    WorkflowTransition.to_stage_id
                    == WorkflowStage.stage_id,
                    WorkflowTransition.workflow_version_id
                    == WorkflowStage.workflow_version_id,
                ),
            )
            .where(
                WorkflowTransition.workflow_version_id
                == version_id,
                WorkflowTransition.from_stage_id
                == case.current_stage_id,
                WorkflowTransition.to_stage_id
                == to_stage_id,
            )
        )

        if target_key is None:

            return reject(
                "workflow_transition_not_allowed",
                409,
            )

        # Persist the movement

        history = CaseStageHistory(
            case_id=case.case_id,
            workflow_version_id=version_id,
            from_stage_id=case.current_stage_id,
            to_stage_id=to_stage_id,
            changed_by=actor.user_id,
        )

        case.current_stage_id = to_stage_id
        case.case_stage = target_key
        case.updated_by = actor.user_id

        db.session.add(history)

        add_log({
            "case_id": case.case_id,
            "user_id": actor.user_id,
            "action": AUDIT_ACTIONS["CASE_STAGE_CHANGED"],
            "old_value": source_key,
            "new_value": target_key,
        })

        db.session.flush()

        result = case.serialize()

        result["latest_history_id"] = history.history_id

        db.session.commit()

        return result, 200

    except SQLAlchemyError:

        db.session.rollback()

        return {"error": "Database error"}, 500

    except Exception:

        db.session.rollback()

        raise

def edit_case_status(new_status, case_id, user_id):
    case = db.session.get(Case, case_id)
    user = db.session.get(User, user_id)
    

    if case is None or case.is_deleted:
        return jsonify({"error": "Case not found"}), 404    
    if user is None:
        return jsonify({"error": "User not found"}), 404
    if not user.is_active:
        return jsonify({"error": "User not active"}), 403
    if not new_status:
        return jsonify({"error": "No status to update"}), 400
    
    try:  

        log = {
            "case_id": case_id,
            "user_id": user_id,
            "action": AUDIT_ACTIONS.get("CASE_STATUS_CHANGED"),
            "old_value": case.case_status,
            "new_value": new_status,
        }


        add_log(log)

        case.case_status = new_status
        case.updated_by = user.user_id

        db.session.commit()

        return case.serialize(), 200

    except IntegrityError:
        db.session.rollback()
        return {"error": "Database error"}, 500

def edit_case_type(new_type, case_id, user_id):
    case = db.session.get(Case, case_id)
    user = db.session.get(User, user_id)
    

    if case is None or case.is_deleted:
        return jsonify({"error": "Case not found"}), 404    
    if user is None:
        return jsonify({"error": "User not found"}), 404
    if not user.is_active:
        return jsonify({"error": "User not active"}), 403
    if not new_type:
        return jsonify({"error": "No case type to update"}), 400
    if case.case_type == new_type:
        return {"error": "Case type is already set to this value"}, 400
    
    try:  

        if new_type not in ALLOWED_CASE_TYPES:
                return {"error": f"Invalid case_type: {new_type}"}, 400

      
        log = {
            "case_id": case_id,
            "user_id": user_id,
            "action": AUDIT_ACTIONS.get("CASE_TYPE_CHANGED"),
            "old_value": case.case_type,
            "new_value": new_type,
        }


        add_log(log)

        case.case_type = new_type
        case.updated_by = user.user_id

        db.session.commit()

        return case.serialize(), 200

    except IntegrityError:
        db.session.rollback()
        return {"error": "Database error"}, 500

"""
def edit_case_users(case_data, case_id, user_id):
    case = db.session.get(Case, case_id)
    acting_user = db.session.get(User, user_id)
    action = case_data.get("action")
    user_assigned_ids = case_data.get("user_assigned_ids")

    if case is None or case.is_deleted:
        return jsonify({"error": "Case not found"}), 404    
    if acting_user is None:
        return jsonify({"error": "User not found"}), 404
    if not acting_user.is_active:
        return jsonify({"error": "User not active"}), 403
    if not action:
        return jsonify({"error":"No action to perform with the users"}), 400
    if action not in CASE_USERS_ACTIONS:
        return {"error": "Invalid action. Use 'add' or 'delete'"}, 400
    if not user_assigned_ids:
        return jsonify({"error":"No users to update"}), 400
    if not isinstance(user_assigned_ids, list):
        return {"error": "assigned_user_ids must be a list"}, 400

    users = User.query.filter(User.user_id.in_(user_assigned_ids), User.is_active.is_(True)).all()
     
    if len(users) != len(user_assigned_ids):
        return {"error": "One or more users do not exist or are inactive"}, 404
    
    try:
        old_user_ids = [assigned_user.user_id for assigned_user in case.assigned_users]

        if action == "add":
            current_users = set(case.assigned_users)
            users_to_add = set(users)
            case.assigned_users = list(current_users | users_to_add)

        if action == "delete":
            case.assigned_users = [
                assigned_user
                for assigned_user in case.assigned_users
                if assigned_user not in users
            ]

        new_user_ids = [assigned_user.user_id for assigned_user in case.assigned_users]

        if sorted(old_user_ids) == sorted(new_user_ids):
            return {"error": "Assigned users did not change"}, 400

        add_log({
            "case_id": case.case_id,
            "user_id": acting_user.user_id,
            "action": AUDIT_ACTIONS["CASE_ASSIGNED_USERS_CHANGED"],
            "old_value": str(old_user_ids),
            "new_value": str(new_user_ids),
        })

        case.updated_by = acting_user.user_id

        db.session.commit()
        return case.serialize(), 200

    except IntegrityError:
        db.session.rollback()
        return {"error": "Database error"}, 500
"""
def edit_case_users(case_data, case_id, user_id):

    action = case_data.get("action")
    user_assigned_ids = case_data.get("user_assigned_ids")

    if not 1 <= case_id <= 2_147_483_647:
        return {"error": "Case not found"}, 404

    if not action:
        return {
            "error": "No action to perform with the users"
        }, 400

    if action not in CASE_USERS_ACTIONS:
        return {
            "error": "Invalid action. Use 'add' or 'delete'"
        }, 400

    if not user_assigned_ids:
        return {"error": "No users to update"}, 400

    if not isinstance(user_assigned_ids, list):
        return {
            "error": "assigned_user_ids must be a list"
        }, 400

    try:

        acting_user = db.session.get(User, user_id)

        if acting_user is None:
            return {"error": "User not found"}, 404

        if not acting_user.is_active:
            return {"error": "User not active"}, 403

        users = User.query.filter(
            User.user_id.in_(user_assigned_ids),
            User.is_active.is_(True),
        ).all()

        if len(users) != len(user_assigned_ids):
            return {
                "error": "One or more users do not exist or are inactive"
            }, 404

        case = db.session.scalar(
            select(Case)
            .where(Case.case_id == case_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )

        if case is None or case.is_deleted:

            db.session.rollback()

            return {"error": "Case not found"}, 404

        # Reload membership after obtaining the lock.
        db.session.expire(case, ["assigned_users"])

        old_user_ids = {
            user.user_id
            for user in case.assigned_users
        }

        if action == "add":

            current_users = set(case.assigned_users)
            users_to_add = set(users)

            case.assigned_users = list(
                current_users | users_to_add
            )

        if action == "delete":

            case.assigned_users = [
                assigned_user
                for assigned_user in case.assigned_users
                if assigned_user not in users
            ]

        new_user_ids = {
            user.user_id
            for user in case.assigned_users
        }

        if old_user_ids == new_user_ids:

            db.session.rollback()

            return {
                "error": "Assigned users did not change"
            }, 400

        add_log({
            "case_id": case.case_id,
            "user_id": acting_user.user_id,
            "action": AUDIT_ACTIONS[
                "CASE_ASSIGNED_USERS_CHANGED"
            ],
            "old_value": str(sorted(old_user_ids)),
            "new_value": str(sorted(new_user_ids)),
        })

        new_recipients = new_user_ids - old_user_ids

        for recipient_id in sorted(new_recipients):

            create_notification(
                recipient_id=recipient_id,
                actor_id=acting_user.user_id,
                event_type="case_assigned",
                case_id=case.case_id,
            )

        case.updated_by = acting_user.user_id

        db.session.flush()

        result = case.serialize()

        db.session.commit()

        return result, 200

    except SQLAlchemyError:

        db.session.rollback()

        return {"error": "Database error"}, 500

    except Exception:

        db.session.rollback()
        raise

def edit_case_client(client_id, case_id, user_id):
    case = db.session.get(Case, case_id)
    user = db.session.get(User, user_id)

    if not client_id:
        return jsonify({"error": "No client to update"}), 404
    
    client = db.session.get(Client, client_id)

    if case is None or case.is_deleted:
        return jsonify({"error": "Case not found"}), 404    
    if user is None:
        return jsonify({"error": "User not found"}), 404
    if not user.is_active:
        return jsonify({"error": "User not active"}), 403
          
    if not client:
        return jsonify({"error": "client does not exist or is inactive"}), 400
    if client_id == case.client_id:
        return jsonify({"error":"client already assigned to this case"}), 400
    
    try:

          
        log = {
            "case_id": case_id,
            "user_id": user_id,
            "action": AUDIT_ACTIONS.get("CASE_CLIENT_CHANGED"),
            "old_value": str(case.client_id),
            "new_value": str(client_id),
        }


        add_log(log)

        case.client_id = client_id
        case.updated_by = user.user_id

        db.session.commit()

        return case.serialize(), 200

    except IntegrityError:
        db.session.rollback()
        return {"error": "Database error"}, 500

def delete_case(case_id, user_id):
    case = db.session.get(Case, case_id)
    user = db.session.get(User, user_id)
    if case is None or case.is_deleted:
        return jsonify({"error": "Case not found"}), 404
    if user is None:
        return jsonify({"error": "User not found"}), 404
    if not user.is_active:
        return jsonify({"error": "User not active"}), 403
    if user.user_role != USER_ROLES["ADMIN"]:
        return {"error": "User not authorized"}, 403
    try:
        case.is_deleted = True
        case.deleted_at = datetime.now(timezone.utc)
        case.deleted_by = user.user_id
        add_log({
            "case_id": case.case_id,
            "user_id": user.user_id,
            "action": AUDIT_ACTIONS.get("CASE_SOFT_DELETED"),
            "old_value": "active",
            "new_value": "deleted",
        })

        case.updated_by = user.user_id
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return {"error": "Database error"}, 500  
    return "", 204


def get_allowed_transitions(case_id, user_id):

    if not _is_valid_transition_id(case_id):
        return {"error": "case_not_found"}, 404

    actor = db.session.get(User, user_id)

    latest_history = (
        select(CaseStageHistory.history_id)
        .where(CaseStageHistory.case_id == Case.case_id)
        .order_by(CaseStageHistory.history_id.desc())
        .limit(1)
        .correlate(Case)
        .scalar_subquery()
    )

    row = db.session.execute(
        select(
            Case.case_id,
            Case.workflow_version_id,
            Case.current_stage_id,
            Case.case_stage,
            Case.is_deleted,
            WorkflowVersion.status.label("version_status"),
            WorkflowStage.stage_key.label("source_key"),
            latest_history.label("latest_history_id"),
            Case.assigned_users.any(
                User.user_id == user_id
            ).label("is_assigned"),
        )
        .select_from(Case)
        .outerjoin(
            WorkflowVersion,
            WorkflowVersion.workflow_version_id
            == Case.workflow_version_id,
        )
        .outerjoin(
            WorkflowStage,
            and_(
                WorkflowStage.workflow_version_id
                == Case.workflow_version_id,
                WorkflowStage.stage_id
                == Case.current_stage_id,
            ),
        )
        .where(Case.case_id == case_id)
    ).one_or_none()

    if row is None or row.is_deleted:

        return {"error": "case_not_found"}, 404

    if actor.user_role != USER_ROLES["ADMIN"]:

        if (
            actor.user_role != USER_ROLES["STAFF"]
            or not row.is_assigned
        ):

            return {"error": "case_transition_forbidden"}, 403

    if (
        row.workflow_version_id is None
        or row.current_stage_id is None
    ):

        return {"error": "case_workflow_not_assigned"}, 409

    if row.version_status not in ("published", "retired"):

        return {"error": "workflow_version_not_executable"}, 409

    if (
        row.source_key is None
        or row.source_key != row.case_stage
    ):

        return {"error": "case_stage_inconsistent"}, 409

    destinations = db.session.scalars(
        select(WorkflowStage)
        .join(
            WorkflowTransition,
            and_(
                WorkflowTransition.to_stage_id
                == WorkflowStage.stage_id,
                WorkflowTransition.workflow_version_id
                == WorkflowStage.workflow_version_id,
            ),
        )
        .where(
            WorkflowTransition.workflow_version_id
            == row.workflow_version_id,
            WorkflowTransition.from_stage_id
            == row.current_stage_id,
        )
        .order_by(WorkflowStage.stage_id)
    ).all()

    return {
        "case_id": case_id,
        "workflow_version_id": row.workflow_version_id,
        "current_stage_id": row.current_stage_id,
        "latest_history_id": row.latest_history_id,
        "allowed_next_stages": [
            {
                "stage_id": stage.stage_id,
                "stage_key": stage.stage_key,
                "stage_name": stage.stage_name,
                "is_terminal": stage.is_terminal,
            }
            for stage in destinations
        ],
    }, 200

  
    
