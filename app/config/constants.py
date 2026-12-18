import string

ALLOWED_STAGE_TRANSITIONS = {
                    "intake": ["document_collection"],
                    "document_collection": ["review"],
                    "review": ["edits"],
                    "edits": ["pending_submission", "review"],
                    "pending_submission": ["submitted"],
                    "submitted": ["closed"],
                    "closed": [],
                }

AUDIT_ACTIONS = {
    "CASE_STAGE_CHANGED": "case_stage_changed",
    "CASE_STATUS_CHANGED": "case_status_changed",
    "CASE_TYPE_CHANGED": "case_type_changed",
    "CASE_CLIENT_CHANGED": "case_client_changed",
    "CASE_SOFT_DELETED": "case_soft_deleted",
    "CASE_ASSIGNED_USERS_CHANGED": "case_assigned_users_changed",
    "CASE_NOTE_CREATED": "case_note_created",
    "CASE_TASK_CREATED": "case_task_created",
    "CASE_TASK_STATUS_CHANGED": "case_task_status_changed",
    "CASE_TASK_REASSIGNED": "case_task_reassigned",
}

ALLOWED_CASE_TYPES = ["VAWA","CP","AOS","FOIA"]

CASE_USERS_ACTIONS = ["delete", "add"]

USER_ROLES = {
    "ADMIN": "admin",
    "STAFF": "staff",
}

letters = string.ascii_letters
chars = ["!","@","#","$","%","^","&","*","(","|",")",".","="]

TASK_PRIORITIES = ("low", "normal", "high")

TASK_STATUSES = (
    "pending",
    "in_progress",
    "completed",
    "cancelled",
)

ALLOWED_TASK_TRANSITIONS = {
    "pending": {"in_progress", "cancelled"},
    "in_progress": {"pending", "completed", "cancelled"},
    "completed": set(),
    "cancelled": set(),
}