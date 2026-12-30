from app.extensions.extensions import db
from app.models.models import WorkflowAuditLog


def add_workflow_audit(
    *,
    user_id,
    action,
    workflow_id=None,
    workflow_version_id=None,
):

    log = WorkflowAuditLog(
        user_id=user_id,
        action=action,
        workflow_id=workflow_id,
        workflow_version_id=workflow_version_id,
    )

    db.session.add(log)