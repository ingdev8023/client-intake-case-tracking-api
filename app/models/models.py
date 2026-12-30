from flask import Flask
from datetime import datetime, date, timezone
from sqlalchemy import ForeignKey, String, Integer
from sqlalchemy.orm import relationship, deferred
from app.extensions.extensions import db
from app.config.constants import MAX_DOCUMENT_SIZE

users_cases = db.Table('users_cases',
    db.Column('user_id', db.Integer, db.ForeignKey('user.user_id')),
    db.Column('case_id', db.Integer, db.ForeignKey('cases.case_id'))
)

class User(db.Model):
    __tablename__ = 'user'

    user_id = db.Column(db.Integer, primary_key=True)
    user_name = db.Column(db.String(100), nullable=False)
    user_email = db.Column(db.String(120), unique=True, nullable=False)
    user_role = db.Column(db.String(50))
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
    is_active = db.Column(db.Boolean, default= True)
    user_password = db.Column(db.String(250), nullable=False)

    assigned_cases = db.relationship(
    'Case',
    secondary=users_cases,
    back_populates='assigned_users'
)   
          
    def serialize(self):
        return {
            "user_id": self.user_id,
            "user_name": self.user_name,
            "user_role": self.user_role,
            "user_email": self.user_email,
            "created_at": str(self.created_at)
        }


class Case(db.Model):
    __tablename__ = 'cases'

    __table_args__ = (
        db.ForeignKeyConstraint(
            ["workflow_version_id", "current_stage_id"],
            [
                "workflow_stages.workflow_version_id",
                "workflow_stages.stage_id",
            ],
            name="fk_cases_workflow_stage",
        ),
        db.UniqueConstraint(
            "case_id",
            "workflow_version_id",
            name="uq_cases_id_workflow_version",
        ),
        db.CheckConstraint(
            """
            (
                workflow_version_id IS NULL
                AND current_stage_id IS NULL
            )
            OR
            (
                workflow_version_id IS NOT NULL
                AND current_stage_id IS NOT NULL
            )
            """,
            name="ck_cases_workflow_reference_pair",
        ),
        db.Index(
            "ix_cases_workflow_stage",
            "workflow_version_id",
            "current_stage_id",
        ),
    )


    case_id = db.Column(db.Integer, primary_key =True)
    case_type =  db.Column(db.String(120), unique=False, nullable=False)
    case_status= db.Column(db.String(120), unique=False, nullable=False)
    case_stage = db.Column(db.String(120), unique=False, nullable=False) 

    workflow_version_id = db.Column(
        db.Integer,
        nullable=True,
    )

    current_stage_id = db.Column(
        db.Integer,
        nullable=True,
    )

    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
    updated_at = db.Column(
        db.DateTime,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc)
    )
    updated_by = db.Column(db.Integer, db.ForeignKey("user.user_id"), nullable=True)
    is_deleted = db.Column(db.Boolean, default = False)
    deleted_at = db.Column(db.DateTime, nullable=True)
    deleted_by = db.Column(db.Integer, db.ForeignKey("user.user_id"), nullable=True)     
    
    client_id = db.Column(db.Integer, db.ForeignKey('client.client_id'), nullable= False)

    assigned_users = db.relationship(
    'User',
    secondary=users_cases,
    back_populates='assigned_cases'
)
    tasks = db.relationship('Task', backref='Case')
    notes = db.relationship('Note', backref='Case')
    documents = db.relationship(
    "Document",
    backref="Case",
)

    def serialize(self):
        return {
            "case_id": self.case_id,
            "case_type": self.case_type,
            "case_status": self.case_status,
            "case_stage": self.case_stage,
            "workflow_version_id": self.workflow_version_id,
            "current_stage_id": self.current_stage_id,
            "created_at": str(self.created_at),
            "updated_at": str(self.updated_at),
            "assigned_users": [user.serialize() for user in self.assigned_users],
            "client": self.client.serialize() if self.client else None,
            "is_deleted" : self.is_deleted,
            "deleted_at": self.deleted_at,
            "deleted_by": self.deleted_by,
            "updated_by" : self.updated_by
        }

class AuditLog(db.Model):
    __tablename__ = 'audit_log'

    log_id = db.Column(db.Integer, primary_key =True)
    case_id = db.Column(db.Integer,db.ForeignKey("cases.case_id"), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("user.user_id"), nullable=False)
    action = db.Column(db.String(120), unique =False, nullable=False)
    new_value = db.Column(db.String(120), unique =False, nullable=True)
    old_value = db.Column(db.String(120), unique =False, nullable=True)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))


    case = db.relationship('Case', backref='audit_log')
    user = db.relationship('User', backref='audit_log')

    def serialize(self):
        return {
            "log_id": self.log_id,
            "case_id": self.case_id,
            "user_id": self.user_id,
            "action": self.action,
            "new_value": self.new_value,
            "old_value": self.old_value,
            "created_at": str(self.created_at)
        }

class Client(db.Model):
    __tablename__ = 'client'

    client_id = db.Column(db.Integer, primary_key =True)
    client_first_name = db.Column(db.String(120), unique=False, nullable=False)
    client_lastname = db.Column(db.String(120), unique=False, nullable=False)
    client_phone = db.Column(db.String(20), unique=False, nullable=False)
    client_email = db.Column(db.String(120), unique=True, nullable=False)
    client_address = db.Column(db.String(240), unique=False, nullable=False)
    client_date_of_birth = db.Column(db.Date, unique=False, nullable=False)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
    updated_at = db.Column(
        db.DateTime,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc)
    )

    cases = db.relationship("Case", backref="client")
    
    def serialize(self):
        return {
            "client_id": self.client_id,
            "client_first_name": self.client_first_name,
            "client_lastname": self.client_lastname,
            "client_phone": self.client_phone,
            "client_email": self.client_email,
            "client_date_of_birth": str(self.client_date_of_birth),
            "client_address": self.client_address,
            "created_at": str(self.created_at),
            "updated_at": str(self.updated_at)
        }



class Note(db.Model):
    __tablename__ = 'notes'

    __table_args__ = (
        db.Index(
            "ix_notes_case_created_id",
            "case_id",
            "created_at",
            "note_id",
        ),
    )

    note_id = db.Column(db.Integer, primary_key =True, autoincrement=True,)
    note_title = db.Column(db.String(120), unique=False, nullable=False,)
    note_content = db.Column(db.String(500),unique=False, nullable=False,)
    created_at = db.Column(db.DateTime,nullable=False, default=lambda: datetime.now(timezone.utc).replace(
            tzinfo=None
        ),)      
    
    
    case_id = db.Column(db.Integer, db.ForeignKey('cases.case_id'), nullable= False,)
    created_by = db.Column(db.Integer, db.ForeignKey('user.user_id'), nullable=False,)

    def serialize(self):

        timestamp = self.created_at.replace(
            tzinfo=timezone.utc
        )

        return {
            "note_id": self.note_id,
            "note_title": self.note_title,
            "note_content": self.note_content,
            "created_at": timestamp.isoformat().replace(
                "+00:00", "Z"
            ),
            "case_id": self.case_id,
            "created_by": self.created_by

        }


class Task(db.Model):
    __tablename__ = 'tasks'

    __table_args__ = (
        db.CheckConstraint(
            "task_priority IN ('low', 'normal', 'high')",
            name="ck_tasks_priority",
        ),
        db.CheckConstraint(
            "task_status IN "
            "('pending', 'in_progress', 'completed', 'cancelled')",
            name="ck_tasks_status",
        ),
        db.Index(
            "ix_tasks_case_created_id",
            "case_id",
            "created_at",
            "task_id",
        ),
        db.Index(
            "ix_tasks_assignee_created_id",
            "assigned_to",
            "created_at",
            "task_id",
        ),
    )

    task_id = db.Column(db.Integer, primary_key =True, autoincrement=True,)
    task_title= db.Column(db.String(120), unique=False, nullable=False,)
    task_description = db.Column(db.String(500), nullable=False,)
    task_priority = db.Column(db.String(120), nullable=False,)
    task_status = db.Column(db.String(120), nullable=False,)

    due_date = db.Column(db.Date,nullable=True)

    created_at = db.Column(db.DateTime,nullable=False, default=lambda: datetime.now(timezone.utc).replace(
            tzinfo=None),)
    
    updated_at = db.Column(db.DateTime,
        nullable=False,
        default=lambda: datetime.now(timezone.utc).replace(
            tzinfo=None
        ),
        onupdate=lambda: datetime.now(timezone.utc).replace(
            tzinfo=None
        ),
    )

    assigned_to = db.Column(db.Integer, db.ForeignKey("user.user_id"), nullable=False)
    case_id = db.Column(db.Integer, db.ForeignKey('cases.case_id'), nullable= False)
    created_by = db.Column(db.Integer, db.ForeignKey('user.user_id'), nullable= False)

    def serialize(self):
        return {
            "task_id": self.task_id,
            "task_title": self.task_title,
            "task_description": self.task_description,
            "task_priority": self.task_priority,
            "task_status": self.task_status,
            "due_date": (
                self.due_date.isoformat()
                if self.due_date is not None
                else None
            ),
            "created_at": self.created_at.replace(
                tzinfo=timezone.utc
            ).isoformat().replace("+00:00", "Z"),
            "updated_at": self.updated_at.replace(
                tzinfo=timezone.utc
            ).isoformat().replace("+00:00", "Z"),
            "assigned_to": self.assigned_to,
            "case_id": self.case_id,
            "created_by": self.created_by

        }


class Document(db.Model):

    __tablename__ = "documents"

    __table_args__ = (
        db.CheckConstraint(
            f"size_bytes BETWEEN 1 AND {MAX_DOCUMENT_SIZE}",
            name="ck_documents_size",
        ),
        db.Index(
            "ix_documents_case_created_id",
            "case_id",
            "created_at",
            "document_id",
        ),
    )

    document_id = db.Column(
        db.Integer,
        primary_key=True,
        autoincrement=True,
    )

    case_id = db.Column(
        db.Integer,
        db.ForeignKey("cases.case_id"),
        nullable=False,
    )

    uploaded_by = db.Column(
        db.Integer,
        db.ForeignKey("user.user_id"),
        nullable=False,
    )

    original_filename = db.Column(
        db.String(255),
        nullable=False,
    )

    content_type = db.Column(
        db.String(120),
        nullable=False,
    )

    size_bytes = db.Column(
        db.Integer,
        nullable=False,
    )

    sha256 = db.Column(
        db.String(64),
        nullable=False,
    )

    content = deferred(
        db.Column(
            db.LargeBinary,
            nullable=False,
        )
    )

    created_at = db.Column(
        db.DateTime,
        nullable=False,
        default=lambda: datetime.now(
            timezone.utc
        ).replace(tzinfo=None),
    )

    def serialize(self):

        return {
            "document_id": self.document_id,
            "case_id": self.case_id,
            "uploaded_by": self.uploaded_by,
            "original_filename": self.original_filename,
            "content_type": self.content_type,
            "size_bytes": self.size_bytes,
            "sha256": self.sha256,
            "created_at": self.created_at.replace(
                tzinfo=timezone.utc
            ).isoformat().replace("+00:00", "Z"),
        }


class Notification(db.Model):

    __tablename__ = "notifications"

    __table_args__ = (
        db.CheckConstraint(
            """
            (event_type = 'case_assigned'
                AND task_id IS NULL)
            OR
            (event_type IN (
                'task_assigned',
                'task_reassigned'
            ) AND task_id IS NOT NULL)
            """,
            name="ck_notifications_event_reference",
        ),
        db.Index(
            "ix_notifications_recipient_created_id",
            "recipient_id",
            "created_at",
            "notification_id",
        ),
        db.Index(
            "ix_notifications_recipient_read",
            "recipient_id",
            "read_at",
        ),
    )

    notification_id = db.Column(
        db.Integer,
        primary_key=True,
        autoincrement=True,
    )

    recipient_id = db.Column(
        db.Integer,
        db.ForeignKey("user.user_id"),
        nullable=False,
    )

    actor_id = db.Column(
        db.Integer,
        db.ForeignKey("user.user_id"),
        nullable=False,
    )

    case_id = db.Column(
        db.Integer,
        db.ForeignKey("cases.case_id"),
        nullable=False,
    )

    task_id = db.Column(
        db.Integer,
        db.ForeignKey("tasks.task_id"),
        nullable=True,
    )

    event_type = db.Column(
        db.String(50),
        nullable=False,
    )

    created_at = db.Column(
        db.DateTime,
        nullable=False,
        default=lambda: datetime.now(
            timezone.utc
        ).replace(tzinfo=None),
    )

    read_at = db.Column(
        db.DateTime,
        nullable=True,
    )

    def serialize(self):

        return {
            "notification_id": self.notification_id,
            "recipient_id": self.recipient_id,
            "actor_id": self.actor_id,
            "case_id": self.case_id,
            "task_id": self.task_id,
            "event_type": self.event_type,
            "created_at": self.created_at.replace(
                tzinfo=timezone.utc
            ).isoformat().replace("+00:00", "Z"),
            "read_at": (
                self.read_at.replace(
                    tzinfo=timezone.utc
                ).isoformat().replace("+00:00", "Z")
                if self.read_at is not None
                else None
            ),
            "is_read": self.read_at is not None,
        }

class Workflow(db.Model):

    __tablename__ = "workflows"

    __table_args__ = (
        db.UniqueConstraint(
            "workflow_key",
            name="uq_workflows_key",
        ),
    )

    workflow_id = db.Column(
        db.Integer,
        primary_key=True,
        autoincrement=True,
    )

    workflow_key = db.Column(
        db.String(80),
        nullable=False,
    )

    workflow_name = db.Column(
        db.String(120),
        nullable=False,
    )

    created_at = db.Column(
        db.DateTime,
        nullable=False,
        default=lambda: datetime.now(
            timezone.utc
        ).replace(tzinfo=None),
    )

class WorkflowVersion(db.Model):

    __tablename__ = "workflow_versions"

    __table_args__ = (
        db.UniqueConstraint(
            "workflow_id",
            "version_number",
            name="uq_workflow_versions_number",
        ),
        db.CheckConstraint(
            "version_number > 0",
            name="ck_workflow_versions_positive_number",
        ),
        db.CheckConstraint(
            "status IN ('draft', 'published', 'retired')",
            name="ck_workflow_versions_status",
        ),
    )

    workflow_version_id = db.Column(
        db.Integer,
        primary_key=True,
        autoincrement=True,
    )

    workflow_id = db.Column(
        db.Integer,
        db.ForeignKey("workflows.workflow_id"),
        nullable=False,
    )

    version_number = db.Column(
        db.Integer,
        nullable=False,
    )

    status = db.Column(
        db.String(20),
        nullable=False,
        default="draft",
    )

    created_at = db.Column(
        db.DateTime,
        nullable=False,
        default=lambda: datetime.now(
            timezone.utc
        ).replace(tzinfo=None),
    )


class WorkflowStage(db.Model):

    __tablename__ = "workflow_stages"

    __table_args__ = (
        db.UniqueConstraint(
            "workflow_version_id",
            "stage_key",
            name="uq_workflow_stages_key",
        ),
        db.UniqueConstraint(
            "workflow_version_id",
            "stage_id",
            name="uq_workflow_stages_version_stage",
        ),
        db.CheckConstraint(
            "NOT (is_initial AND is_terminal)",
            name="ck_workflow_stages_distinct_markers",
),
    )

    stage_id = db.Column(
        db.Integer,
        primary_key=True,
        autoincrement=True,
    )

    workflow_version_id = db.Column(
        db.Integer,
        db.ForeignKey(
            "workflow_versions.workflow_version_id"
        ),
        nullable=False,
    )

    stage_key = db.Column(
        db.String(80),
        nullable=False,
    )

    stage_name = db.Column(
        db.String(120),
        nullable=False,
    )
    is_initial = db.Column(
    db.Boolean,
    nullable=False,
    default=False,
    server_default=db.false(),
    )
    is_terminal = db.Column(
    db.Boolean,
    nullable=False,
    default=False,
    server_default=db.false(),
    )

class WorkflowTransition(db.Model):

    __tablename__ = "workflow_transitions"

    __table_args__ = (
        db.ForeignKeyConstraint(
            ["workflow_version_id", "from_stage_id"],
            [
                "workflow_stages.workflow_version_id",
                "workflow_stages.stage_id",
            ],
            name="fk_workflow_transitions_source",
        ),
        db.ForeignKeyConstraint(
            ["workflow_version_id", "to_stage_id"],
            [
                "workflow_stages.workflow_version_id",
                "workflow_stages.stage_id",
            ],
            name="fk_workflow_transitions_target",
        ),
        db.UniqueConstraint(
            "workflow_version_id",
            "from_stage_id",
            "to_stage_id",
            name="uq_workflow_transitions_edge",
        ),
        db.CheckConstraint(
            "from_stage_id != to_stage_id",
            name="ck_workflow_transitions_no_self_loop",
        ),
    )

    transition_id = db.Column(
        db.Integer,
        primary_key=True,
        autoincrement=True,
    )

    workflow_version_id = db.Column(
        db.Integer,
        db.ForeignKey(
            "workflow_versions.workflow_version_id"
        ),
        nullable=False,
    )

    from_stage_id = db.Column(
        db.Integer,
        nullable=False,
    )

    to_stage_id = db.Column(
        db.Integer,
        nullable=False,
    )


class CaseStageHistory(db.Model):

    __tablename__ = "case_stage_history"

    __table_args__ = (
        db.ForeignKeyConstraint(
            ["case_id", "workflow_version_id"],
            [
                "cases.case_id",
                "cases.workflow_version_id",
            ],
            name="fk_case_stage_history_case_version",
        ),
        db.ForeignKeyConstraint(
            ["workflow_version_id", "from_stage_id"],
            [
                "workflow_stages.workflow_version_id",
                "workflow_stages.stage_id",
            ],
            name="fk_case_stage_history_source",
        ),
        db.ForeignKeyConstraint(
            ["workflow_version_id", "to_stage_id"],
            [
                "workflow_stages.workflow_version_id",
                "workflow_stages.stage_id",
            ],
            name="fk_case_stage_history_target",
        ),
        db.CheckConstraint(
            """
            from_stage_id IS NULL
            OR from_stage_id != to_stage_id
            """,
            name="ck_case_stage_history_no_self_loop",
        ),
        db.Index(
            "uq_case_stage_history_initialization",
            "case_id",
            unique=True,
            postgresql_where=db.text(
                "from_stage_id IS NULL"
            ),
            sqlite_where=db.text(
                "from_stage_id IS NULL"
            ),
        ),
        db.Index(
            "ix_case_stage_history_chronological",
            "case_id",
            "changed_at",
            "history_id",
        ),
    )

    history_id = db.Column(
        db.Integer,
        primary_key=True,
        autoincrement=True,
    )

    case_id = db.Column(
        db.Integer,
        nullable=False,
    )

    workflow_version_id = db.Column(
        db.Integer,
        nullable=False,
    )

    from_stage_id = db.Column(
        db.Integer,
        nullable=True,
    )

    to_stage_id = db.Column(
        db.Integer,
        nullable=False,
    )

    changed_by = db.Column(
        db.Integer,
        db.ForeignKey("user.user_id"),
        nullable=False,
    )

    changed_at = db.Column(
        db.DateTime,
        nullable=False,
        default=lambda: datetime.now(
            timezone.utc
        ).replace(tzinfo=None),
    )


class WorkflowAuditLog(db.Model):

    __tablename__ = "workflow_audit_log"

    __table_args__ = (
        db.CheckConstraint(
            """
            (
                workflow_id IS NOT NULL
                AND workflow_version_id IS NULL
            )
            OR
            (
                workflow_id IS NULL
                AND workflow_version_id IS NOT NULL
            )
            """,
            name="ck_workflow_audit_target",
        ),
    )

    log_id = db.Column(
        db.Integer,
        primary_key=True,
        autoincrement=True,
    )

    workflow_id = db.Column(
        db.Integer,
        db.ForeignKey("workflows.workflow_id"),
        nullable=True,
    )

    workflow_version_id = db.Column(
        db.Integer,
        db.ForeignKey(
            "workflow_versions.workflow_version_id"
        ),
        nullable=True,
    )

    user_id = db.Column(
        db.Integer,
        db.ForeignKey("user.user_id"),
        nullable=False,
    )

    action = db.Column(
        db.String(120),
        nullable=False,
    )

    created_at = db.Column(
        db.DateTime,
        nullable=False,
        default=lambda: datetime.now(
            timezone.utc
        ).replace(tzinfo=None),
    )



    
    