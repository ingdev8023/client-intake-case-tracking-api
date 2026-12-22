
from datetime import datetime, timezone

from sqlalchemy import select, func, update
from sqlalchemy.exc import SQLAlchemyError

from app.extensions.extensions import db
from app.models.models import Notification


def get_notifications(user_id, page=1, limit=10):
    """Retrieve the authenticated user's notification inbox."""

    try:
        page = int(page)
        limit = int(limit)

    except (TypeError, ValueError):
        return {"error": "Invalid pagination"}, 400

    if page < 1 or not 1 <= limit <= 100:
        return {"error": "Invalid pagination"}, 400

    try:

        predicate = Notification.recipient_id == user_id

        total_items = db.session.scalar(
            select(func.count())
            .select_from(Notification)
            .where(predicate)
        )

        total_pages = (total_items + limit - 1) // limit

        items = []

        if page <= total_pages:

            query = (
                select(Notification)
                .where(predicate)
                .order_by(
                    Notification.created_at.desc(),
                    Notification.notification_id.desc(),
                )
                .limit(limit)
                .offset((page - 1) * limit)
            )

            notifications = db.session.scalars(query).all()

            items = [
                notification.serialize()
                for notification in notifications
            ]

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


def get_unread_count(user_id):
    """Count unread notifications belonging to the user."""

    try:

        count = db.session.scalar(
            select(func.count())
            .select_from(Notification)
            .where(
                Notification.recipient_id == user_id,
                Notification.read_at.is_(None),
            )
        )

        return {"unread_count": count}, 200

    except SQLAlchemyError:
        db.session.rollback()

        return {"error": "Database error"}, 500


def mark_notification_read(notification_id, user_id):
    """Mark an owned notification as read idempotently."""

    if not 1 <= notification_id <= 2_147_483_647:
        return {"error": "Notification not found"}, 404

    try:

        predicates = (
            Notification.notification_id == notification_id,
            Notification.recipient_id == user_id,
        )

        db.session.execute(
            update(Notification)
            .where(
                *predicates,
                Notification.read_at.is_(None),
            )
            .values(
                read_at=datetime.now(
                    timezone.utc
                ).replace(tzinfo=None)
            )
        )

        notification = db.session.scalar(
            select(Notification)
            .where(*predicates)
            .execution_options(populate_existing=True)
        )

        if notification is None:
            db.session.rollback()

            return {"error": "Notification not found"}, 404

        result = notification.serialize()

        db.session.commit()

        return result, 200

    except SQLAlchemyError:
        db.session.rollback()

        return {"error": "Database error"}, 500

    except Exception:
        db.session.rollback()
        raise

def create_notification(
    *,
    recipient_id,
    actor_id,
    event_type,
    case_id,
    task_id=None,
):
    """Stage a notification in the caller's transaction."""

    if recipient_id == actor_id:
        return None

    notification = Notification(
        recipient_id=recipient_id,
        actor_id=actor_id,
        event_type=event_type,
        case_id=case_id,
        task_id=task_id,
    )

    db.session.add(notification)

    return notification
