
import re

from datetime import date, datetime, timezone

from sqlalchemy import select, func
from sqlalchemy.exc import SQLAlchemyError

from app.extensions.extensions import db
from app.models.models import Case, Task, User
from app.config.constants import (
    TASK_PRIORITIES,
    TASK_STATUSES,
    ALLOWED_TASK_TRANSITIONS,
    AUDIT_ACTIONS,
    USER_ROLES,
)
from app.services.audit_log import add_log
from app.services.notifications import create_notification

def get_locked_task(case_id, task_id):
    """Lock the parent case before locking its task."""

    if not (
        1 <= case_id <= 2_147_483_647
        and 1 <= task_id <= 2_147_483_647
    ):
        return None

    case = db.session.scalar(
        select(Case)
        .where(Case.case_id == case_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )

    if case is None or case.is_deleted is not False:
        return None

    task = db.session.scalar(
        select(Task)
        .where(
            Task.task_id == task_id,
            Task.case_id == case_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )

    return task


def validate_task_data(task_data):
    """Validate and normalize task creation data."""

    if not isinstance(task_data, dict):
        raise ValueError("Invalid JSON object")

    required_fields = {
        "task_title",
        "task_description",
        "task_priority",
        "assigned_to",
    }

    allowed_fields = required_fields | {"due_date"}

    if not required_fields.issubset(task_data):
        raise ValueError("Missing required task fields")

    if set(task_data) - allowed_fields:
        raise ValueError("Unexpected task fields")

    validated = {}

    fields = {
        "task_title": 120,
        "task_description": 500,
    }

    for field, max_length in fields.items():
        value = task_data[field]

        if not isinstance(value, str):
            raise ValueError(f"{field} must be a string")

        value = value.strip()

        if not 1 <= len(value) <= max_length:
            raise ValueError(f"Invalid {field} length")

        if "\x00" in value:
            raise ValueError(f"{field} contains invalid characters")

        validated[field] = value

    priority = task_data["task_priority"]

    if priority not in TASK_PRIORITIES:
        raise ValueError("Invalid task priority")

    validated["task_priority"] = priority

    assigned_to = task_data["assigned_to"]

    if (
        type(assigned_to) is not int
        or not 1 <= assigned_to <= 2_147_483_647
    ):
        raise ValueError("Invalid assigned user ID")

    validated["assigned_to"] = assigned_to

    due_date = task_data.get("due_date")

    if due_date is not None:
        if (
            not isinstance(due_date, str)
            or not re.fullmatch(
                r"[0-9]{4}-[0-9]{2}-[0-9]{2}",
                due_date,
            )
        ):
            raise ValueError("due_date must use YYYY-MM-DD")

        try:
            due_date = date.fromisoformat(due_date)

        except ValueError:
            raise ValueError("Invalid due date") from None

    validated["due_date"] = due_date

    return validated


def get_authorized_actor(user_id):
    """Resolve an active user with a supported role."""

    user = db.session.get(User, user_id)

    if user is None:
        return None, ({"error": "User not found"}, 404)

    if not user.is_active:
        return None, ({"error": "User not active"}, 403)

    if user.user_role not in USER_ROLES.values():
        return None, ({"error": "User not authorized"}, 403)

    return user, None


def add_task(case_id, task_data, user_id):
    """Create a task and its audit event atomically."""

    try:
        validated = validate_task_data(task_data)

    except ValueError as exc:
        return {"error": str(exc)}, 400

    if not 1 <= case_id <= 2_147_483_647:
        return {"error": "Case not found"}, 404

    try:
        actor, error = get_authorized_actor(user_id)

        if error is not None:
            return error

        if (
            actor.user_role == USER_ROLES["STAFF"]
            and validated["assigned_to"] != actor.user_id
        ):
            return {
                "error": "Staff can only assign tasks to themselves"
            }, 403

        case = db.session.scalar(
            select(Case)
            .where(Case.case_id == case_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )

        if case is None or case.is_deleted is not False:
            db.session.rollback()
            return {"error": "Case not found"}, 404

        assignee = db.session.get(
            User,
            validated["assigned_to"],
            populate_existing=True,
        )

        if assignee is None:
            db.session.rollback()
            return {"error": "Assigned user not found"}, 404

        if (
            not assignee.is_active
            or assignee.user_role not in USER_ROLES.values()
        ):
            db.session.rollback()
            return {"error": "Assigned user is not eligible"}, 400

        now = datetime.now(timezone.utc).replace(tzinfo=None)

        task = Task(
            **validated,
            task_status="pending",
            case_id=case.case_id,
            created_by=actor.user_id,
            created_at=now,
            updated_at=now,
        )

        db.session.add(task)
        db.session.flush()

        add_log({
            "case_id": case.case_id,
            "user_id": actor.user_id,
            "action": AUDIT_ACTIONS["CASE_TASK_CREATED"],
            "old_value": None,
            "new_value": str(task.task_id),
        })

        create_notification(
            recipient_id=task.assigned_to,
            actor_id=actor.user_id,
            event_type="task_assigned",
            case_id=task.case_id,
            task_id=task.task_id,
        )

        result = task.serialize()

        db.session.commit()

        return result, 201

    except SQLAlchemyError:
        db.session.rollback()

        return {"error": "Database error"}, 500



def get_tasks(
    user_id,
    *,
    case_id=None,
    page=1,
    limit=10,
    status=None,
    priority=None,
    assigned_to=None,
):
    """Retrieve case tasks or an authorized work queue."""

    try:
        page = int(page)
        limit = int(limit)

    except (TypeError, ValueError):
        return {"error": "Invalid pagination"}, 400

    if page < 1 or not 1 <= limit <= 100:
        return {"error": "Invalid pagination"}, 400

    if status is not None and status not in TASK_STATUSES:
        return {"error": "Invalid task status"}, 400

    if priority is not None and priority not in TASK_PRIORITIES:
        return {"error": "Invalid task priority"}, 400

    if assigned_to is not None:
        try:
            assigned_to = int(assigned_to)

        except (TypeError, ValueError):
            return {"error": "Invalid assigned user ID"}, 400

        if not 1 <= assigned_to <= 2_147_483_647:
            return {"error": "Invalid assigned user ID"}, 400

    try:
        actor, error = get_authorized_actor(user_id)

        if error is not None:
            return error

        predicates = [Case.is_deleted.is_(False)]

        # Case-specific task history.
        if case_id is not None:
            if not 1 <= case_id <= 2_147_483_647:
                return {"error": "Case not found"}, 404

            case = db.session.get(Case, case_id)

            if case is None or case.is_deleted is not False:
                return {"error": "Case not found"}, 404

            predicates.append(Task.case_id == case_id)

        # Operational work queue.
        else:
            if actor.user_role == USER_ROLES["STAFF"]:

                if (
                    assigned_to is not None
                    and assigned_to != actor.user_id
                ):
                    return {"error": "User not authorized"}, 403

                predicates.append(
                    Task.assigned_to == actor.user_id
                )

            elif assigned_to is not None:
                predicates.append(
                    Task.assigned_to == assigned_to
                )

        if status is not None:
            predicates.append(Task.task_status == status)

        if priority is not None:
            predicates.append(Task.task_priority == priority)

        count_query = (
            select(func.count())
            .select_from(Task)
            .join(Case, Case.case_id == Task.case_id)
            .where(*predicates)
        )

        total_items = db.session.scalar(count_query)

        total_pages = (total_items + limit - 1) // limit

        items = []

        if page <= total_pages:
            query = (
                select(Task)
                .join(Case, Case.case_id == Task.case_id)
                .where(*predicates)
                .order_by(
                    Task.created_at.desc(),
                    Task.task_id.desc(),
                )
                .limit(limit)
                .offset((page - 1) * limit)
            )

            tasks = db.session.scalars(query).all()

            items = [task.serialize() for task in tasks]

        return {
            "items": items,
            "pagination": {
                "page": page,
                "limit": limit,
                "total_items": total_items,
                "total_pages": total_pages,
            },
        }, 200

    except SQLAlchemyError:
        db.session.rollback()

        return {"error": "Database error"}, 500

def update_task_status(case_id, task_id, task_data, user_id):
    """Update a task through its permitted lifecycle."""

    if (
        not isinstance(task_data, dict)
        or set(task_data) != {"task_status"}
    ):
        return {"error": "Invalid task status payload"}, 400

    new_status = task_data["task_status"]

    if new_status not in TASK_STATUSES:
        return {"error": "Invalid task status"}, 400

    try:
        actor, error = get_authorized_actor(user_id)

        if error is not None:
            db.session.rollback()
            return error

        task = get_locked_task(case_id, task_id)

        if task is None:
            db.session.rollback()
            return {"error": "Task not found"}, 404

        is_admin = actor.user_role == USER_ROLES["ADMIN"]

        if not is_admin and task.assigned_to != actor.user_id:
            db.session.rollback()
            return {"error": "User not authorized"}, 403

        old_status = task.task_status

        # Idempotent no-op.
        if old_status == new_status:
            result = task.serialize()
            db.session.rollback()
            return result, 200

        if new_status == "cancelled" and not is_admin:
            db.session.rollback()
            return {
                "error": "Only administrators can cancel tasks"
            }, 403

        allowed_transitions = ALLOWED_TASK_TRANSITIONS.get(
            old_status, set()
        )

        if new_status not in allowed_transitions:
            db.session.rollback()
            return {
                "error": "Invalid task status transition"
            }, 409

        task.task_status = new_status

        db.session.flush()

        add_log({
            "case_id": task.case_id,
            "user_id": actor.user_id,
            "action": AUDIT_ACTIONS["CASE_TASK_STATUS_CHANGED"],
            "old_value": (
                f"task:{task.task_id}:status:{old_status}"
            ),
            "new_value": (
                f"task:{task.task_id}:status:{new_status}"
            ),
        })

        result = task.serialize()

        db.session.commit()

        return result, 200

    except SQLAlchemyError:
        db.session.rollback()

        return {"error": "Database error"}, 500


def reassign_task(case_id, task_id, task_data, user_id):
    """Change the responsible user of a nonterminal task."""

    if (
        not isinstance(task_data, dict)
        or set(task_data) != {"assigned_to"}
    ):
        return {"error": "Invalid assignment payload"}, 400

    assigned_to = task_data["assigned_to"]

    if (
        type(assigned_to) is not int
        or not 1 <= assigned_to <= 2_147_483_647
    ):
        return {"error": "Invalid assigned user ID"}, 400

    try:
        actor, error = get_authorized_actor(user_id)

        if error is not None:
            db.session.rollback()
            return error

        if actor.user_role != USER_ROLES["ADMIN"]:
            db.session.rollback()
            return {"error": "User not authorized"}, 403

        task = get_locked_task(case_id, task_id)

        if task is None:
            db.session.rollback()
            return {"error": "Task not found"}, 404

        if task.task_status in {"completed", "cancelled"}:
            db.session.rollback()
            return {
                "error": "Terminal tasks cannot be reassigned"
            }, 409

        assignee = db.session.get(
            User,
            assigned_to,
            populate_existing=True,
        )

        if assignee is None:
            db.session.rollback()
            return {"error": "Assigned user not found"}, 404

        if (
            not assignee.is_active
            or assignee.user_role not in USER_ROLES.values()
        ):
            db.session.rollback()
            return {
                "error": "Assigned user is not eligible"
            }, 400

        old_assignee = task.assigned_to

        # Idempotent no-op.
        if old_assignee == assigned_to:
            result = task.serialize()
            db.session.rollback()
            return result, 200

        task.assigned_to = assigned_to

        db.session.flush()

        add_log({
            "case_id": task.case_id,
            "user_id": actor.user_id,
            "action": AUDIT_ACTIONS["CASE_TASK_REASSIGNED"],
            "old_value": (
                f"task:{task.task_id}:assignee:{old_assignee}"
            ),
            "new_value": (
                f"task:{task.task_id}:assignee:{assigned_to}"
            ),
        })

        create_notification(
            recipient_id=assigned_to,
            actor_id=actor.user_id,
            event_type="task_reassigned",
            case_id=task.case_id,
            task_id=task.task_id,
        )
        result = task.serialize()

        db.session.commit()

        return result, 200

    except SQLAlchemyError:
        db.session.rollback()

        return {"error": "Database error"}, 500

