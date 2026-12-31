from functools import wraps

from flask import Blueprint, request, Response, jsonify
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from app.models.models import User
from app.services.clients import add_client, get_clients, get_client, update_client
from app.services.users import add_user, get_users, get_user,deactivate_user, activate_user, login, get_current_user
from app.services.notes import add_note,get_notes
from app.services.audit_log import get_logs
from app.services.tasks import add_task, get_tasks, update_task_status, reassign_task
from app.services.cases import add_case, get_cases, get_case,delete_case, edit_case_stage,edit_case_status, edit_case_type, edit_case_users, edit_case_client, transition_case_stage
from app.extensions.extensions import db, bcrypt, jwt_required, JWTManager,get_jwt_identity
from app.services.documents import (
    add_document,
    get_documents,
    get_document_for_download,
)
from io import BytesIO
from flask import send_file

from app.config.constants import MAX_DOCUMENT_REQUEST_SIZE

from werkzeug.exceptions import (
    BadRequest,
    RequestEntityTooLarge,
    UnsupportedMediaType,
)

from app.services.notifications import (
    get_notifications,
    get_unread_count,
    mark_notification_read,
)

from app.config.constants import USER_ROLES

from app.services.workflow_configuration import (
    create_workflow,
    create_workflow_version,
)

from app.services.workflow_configuration import (
    replace_workflow_graph,
    change_workflow_lifecycle,
)

from app.services.workflow_lifecycle import (
    publish_workflow_version,
    retire_workflow_version,
)

from app.services.workflow_configuration import (
    get_workflow_catalog,
    get_workflow_graph,
)

from app.services.cases import get_allowed_transitions

from app.services.operational_reports import (
    get_operational_snapshot, get_rework_report, get_operational_performance,
)

routes_blueprint = Blueprint("routes", __name__)

def active_jwt_required(route_handler):
    @wraps(route_handler)
    @jwt_required()
    def wrapper(*args, **kwargs):
        current_user_id = get_jwt_identity()
        try:
            user_id = int(current_user_id)
        except (TypeError, ValueError):
            return {"error": "Invalid token identity"}, 401

        user = db.session.get(User, user_id)

        if user is None:
            return {"error": "Authenticated user not found"}, 404

        if not user.is_active:
            return {"error": "User not active"}, 403

        return route_handler(*args, **kwargs)

    return wrapper


def workflow_admin_required(route_handler):

    @wraps(route_handler)
    def wrapper(*args, **kwargs):

        user_id = int(get_jwt_identity())

        user = db.session.get(
            User,
            user_id,
        )

        if (
            user is None
            or not user.is_active
            or user.user_role != USER_ROLES["ADMIN"]
        ):

            return {
                "error": "workflow_configuration_forbidden"
            }, 403

        return route_handler(*args, **kwargs)

    return wrapper


@routes_blueprint.route("/health")
def health():
    return {"message": "API running"}

@routes_blueprint.route("/ready")
def ready():
    try:
        db.session.execute(text("SELECT 1"))
        return {"message": "db running"}
    except SQLAlchemyError:
        db.session.rollback()
        return {"error": "Service Unavailable "}, 503

@routes_blueprint.route("/login", methods=["POST"])
def login_route():
    user_data = request.get_json()
    if not user_data:
        return {"error": "Invalid JSON"}, 400
    return login(user_data)

@routes_blueprint.route("/clients", methods=["POST", "GET"])
@active_jwt_required
def clients():
    if request.method == "POST":
        client_data = request.get_json()
        if not client_data:
            return {"error": "Invalid JSON"}, 400
        return add_client(client_data)
    return get_clients()

@routes_blueprint.route("/clients/<int:client_id>", methods=["PUT", "GET"])
@active_jwt_required
def retrieve_client(client_id):
    if request.method == "PUT":
        client_data= request.get_json()
        if not client_data:
            return {"error": "Invalid JSON"}, 400
        return update_client(client_id,client_data)
    return get_client(client_id)

@routes_blueprint.route("/cases", methods=["POST", "GET"])
@active_jwt_required
def cases():    
    if request.method == "POST":
        case_data = request.get_json()
        if not case_data:
            return {"error": "Invalid JSON"}, 400
        return add_case(case_data,int(get_jwt_identity()),)
    
    return get_cases(request.args.to_dict())

@routes_blueprint.route("/cases/<int:case_id>")
@active_jwt_required
def retrieve_case(case_id):
    return get_case(case_id)

@routes_blueprint.route("/cases/<int:case_id>", methods=["DELETE"])
@active_jwt_required
def case_edit(case_id):
    current_user_identity = get_jwt_identity()
    return delete_case(case_id, current_user_identity)
    
@routes_blueprint.route("/cases/<int:case_id>/stage", methods=["PATCH"])
@active_jwt_required
def case_stage_edit(case_id):
    case_data = request.get_json()
    current_user_identity = get_jwt_identity()
    if not case_data:
        return {"error": "Invalid JSON"}, 400
    return edit_case_stage(case_data.get("case_stage"), case_id,current_user_identity)


@routes_blueprint.route(
    "/cases/<int:case_id>/transition",
    methods=["PATCH"],
)
@active_jwt_required
def case_workflow_transition(case_id):

    payload = request.get_json(silent=True)

    required_fields = {
        "expected_stage_id",
        "expected_history_id",
        "to_stage_id",
    }

    if (
        not isinstance(payload, dict)
        or set(payload) != required_fields
    ):

        return {
            "error": "invalid_transition_input"
        }, 400

    return transition_case_stage(
        case_id=case_id,
        user_id=int(get_jwt_identity()),
        expected_stage_id=payload["expected_stage_id"],
        expected_history_id=payload["expected_history_id"],
        to_stage_id=payload["to_stage_id"],
    )


@routes_blueprint.route("/cases/<int:case_id>/status", methods=["PATCH"])
@active_jwt_required
def case_status_edit(case_id):
    case_data = request.get_json()
    current_user_identity = get_jwt_identity()
    if not case_data:
        return {"error": "Invalid JSON"}, 400
    return edit_case_status(case_data.get("case_status"), case_id,current_user_identity)

@routes_blueprint.route("/cases/<int:case_id>/type", methods=["PATCH"])
@active_jwt_required
def case_type_edit(case_id):
    case_data = request.get_json()
    current_user_identity = get_jwt_identity()
    if not case_data:
        return {"error": "Invalid JSON"}, 400
    return edit_case_type(case_data.get("case_type"), case_id,current_user_identity)

@routes_blueprint.route("/cases/<int:case_id>/users", methods=["PATCH"])
@active_jwt_required
def case_users_edit(case_id):
    case_data = request.get_json()
    current_user_identity = get_jwt_identity()
    if not case_data:
        return {"error": "Invalid JSON"}, 400
    return edit_case_users(case_data, case_id,current_user_identity)

@routes_blueprint.route("/cases/<int:case_id>/client", methods=["PATCH"])
@active_jwt_required
def case_client_edit(case_id):
    case_data = request.get_json()
    current_user_identity = get_jwt_identity()
    if not case_data:
        return {"error": "Invalid JSON"}, 400
    return edit_case_client(case_data.get("client_id"), case_id,current_user_identity)

@routes_blueprint.route("/users", methods=["POST", "GET"])
@active_jwt_required
def users():
    current_user_identity = get_jwt_identity()
    if request.method == "POST":
        user_data = request.get_json()
        if not user_data:
            return {"error": "Invalid JSON"}, 400        
        return add_user(user_data, current_user_identity)
    return get_users(current_user_identity)

@routes_blueprint.route("/users/<int:user_id>", methods=["GET"])
@active_jwt_required
def get_user_route(user_id):
    current_user_identity = get_jwt_identity()
    return get_user(user_id, current_user_identity)

@routes_blueprint.route("/users/<int:user_id>/deactivate", methods=["PATCH"])
@active_jwt_required
def deactivate_user_route(user_id):
    current_user_identity = get_jwt_identity()
    return deactivate_user(user_id,current_user_identity)

@routes_blueprint.route("/users/<int:user_id>/activate", methods=["PATCH"])
@active_jwt_required
def active_user_route(user_id):
    current_user_identity = get_jwt_identity()
    return activate_user(user_id, current_user_identity)    

@routes_blueprint.route("/logs/<int:case_id>")
@active_jwt_required
def get_logs_route(case_id):
    return get_logs(case_id)

@routes_blueprint.route("/auth/me")
@active_jwt_required
def get_current_user_route():
    current_user_id = get_jwt_identity()
    return get_current_user(current_user_id)

@routes_blueprint.route(
    "/cases/<int:case_id>/notes",
    methods=["POST"],
)
@active_jwt_required
def create_case_note(case_id):

    note_data = request.get_json(silent=True)

    current_user_id = int(get_jwt_identity())

    return add_note(
        case_id,
        note_data,
        current_user_id,
    )

@routes_blueprint.route(
    "/cases/<int:case_id>/notes",
    methods=["GET"],
)
@active_jwt_required
def retrieve_case_notes(case_id):

    current_user_id = int(get_jwt_identity())

    return get_notes(
        case_id,
        current_user_id,
        page=request.args.get("page", "1"),
        limit=request.args.get("limit", "10"),
    )


@routes_blueprint.route(
    "/cases/<int:case_id>/tasks",
    methods=["POST"],
)
@active_jwt_required
def create_case_task(case_id):

    return add_task(
        case_id,
        request.get_json(silent=True),
        int(get_jwt_identity()),
    )


@routes_blueprint.route(
    "/cases/<int:case_id>/tasks",
    methods=["GET"],
)
@active_jwt_required
def retrieve_case_tasks(case_id):

    return get_tasks(
        int(get_jwt_identity()),
        case_id=case_id,
        page=request.args.get("page", "1"),
        limit=request.args.get("limit", "10"),
        status=request.args.get("status"),
        priority=request.args.get("priority"),
    )


@routes_blueprint.route(
    "/tasks",
    methods=["GET"],
)
@active_jwt_required
def retrieve_work_queue():

    return get_tasks(
        int(get_jwt_identity()),
        page=request.args.get("page", "1"),
        limit=request.args.get("limit", "10"),
        status=request.args.get("status"),
        priority=request.args.get("priority"),
        assigned_to=request.args.get("assigned_to"),
    )


@routes_blueprint.route(
    "/cases/<int:case_id>/tasks/<int:task_id>/status",
    methods=["PATCH"],
)
@active_jwt_required
def change_task_status(case_id, task_id):

    return update_task_status(
        case_id,
        task_id,
        request.get_json(silent=True),
        int(get_jwt_identity()),
    )


@routes_blueprint.route(
    "/cases/<int:case_id>/tasks/<int:task_id>/assignment",
    methods=["PATCH"],
)
@active_jwt_required
def change_task_assignment(case_id, task_id):

    return reassign_task(
        case_id,
        task_id,
        request.get_json(silent=True),
        int(get_jwt_identity()),
    )


@routes_blueprint.route(
    "/cases/<int:case_id>/documents",
    methods=["POST"],
)
@active_jwt_required
def upload_case_document(case_id):

    request.max_content_length = MAX_DOCUMENT_REQUEST_SIZE

    if request.mimetype != "multipart/form-data":
        return {
            "error": "multipart/form-data is required"
        }, 415

    try:

        files = request.files.getlist("file")

        if (
            len(files) != 1
            or set(request.files.keys()) != {"file"}
            or request.form
        ):
            return {
                "error": "Exactly one document file is required"
            }, 400

        return add_document(
            case_id,
            files[0],
            int(get_jwt_identity()),
        )

    except RequestEntityTooLarge as exc:
        return {"error": exc.description}, 413

    except UnsupportedMediaType as exc:
        return {"error": exc.description}, 415

    except BadRequest:
        return {"error": "Invalid multipart request"}, 400

@routes_blueprint.route(
    "/cases/<int:case_id>/documents",
    methods=["GET"],
)
@active_jwt_required
def retrieve_case_documents(case_id):

    return get_documents(
        case_id,
        int(get_jwt_identity()),
        page=request.args.get("page", "1"),
        limit=request.args.get("limit", "10"),
    )

@routes_blueprint.route(
    "/cases/<int:case_id>/documents/"
    "<int:document_id>/download",
    methods=["GET"],
)
@active_jwt_required
def download_case_document(case_id, document_id):

    result, status = get_document_for_download(
        case_id,
        document_id,
        int(get_jwt_identity()),
    )

    if status != 200:
        return result, status

    response = send_file(
        BytesIO(result["content"]),
        mimetype=result["content_type"],
        as_attachment=True,
        download_name=result["filename"],
        conditional=False,
        etag=False,
        max_age=0,
    )

    response.cache_control.no_store = True
    response.cache_control.private = True

    response.headers[
        "X-Content-Type-Options"
    ] = "nosniff"

    return response


@routes_blueprint.route(
    "/notifications",
    methods=["GET"],
)
@active_jwt_required
def retrieve_notifications():

    return get_notifications(
        int(get_jwt_identity()),
        page=request.args.get("page", "1"),
        limit=request.args.get("limit", "10"),
    )


@routes_blueprint.route(
    "/notifications/unread-count",
    methods=["GET"],
)
@active_jwt_required
def retrieve_unread_notification_count():

    return get_unread_count(
        int(get_jwt_identity())
    )

@routes_blueprint.route(
    "/notifications/<int:notification_id>/read",
    methods=["PATCH"],
)
@active_jwt_required
def read_notification(notification_id):

    return mark_notification_read(
        notification_id,
        int(get_jwt_identity()),
    )



@routes_blueprint.route(
    "/workflows",
    methods=["POST"],
)
@active_jwt_required
@workflow_admin_required
def create_workflow_route():

    payload = request.get_json(silent=True)

    return create_workflow(
        payload,
        user_id=int(get_jwt_identity()),
    )


@routes_blueprint.route(
    "/workflows/<int:workflow_id>/versions",
    methods=["POST"],
)
@active_jwt_required
@workflow_admin_required
def create_workflow_version_route(workflow_id):

    payload = request.get_json(silent=True)

    return create_workflow_version(
        workflow_id,
        payload,
        user_id=int(get_jwt_identity()),
    )


@routes_blueprint.route(
    "/workflow-versions/<int:version_id>/graph",
    methods=["PUT"],
)
@active_jwt_required
@workflow_admin_required
def replace_workflow_graph_route(version_id):

    payload = request.get_json(silent=True)

    return replace_workflow_graph(
        version_id,
        payload,
        user_id=int(get_jwt_identity()),
    )


@routes_blueprint.route(
    "/workflow-versions/<int:version_id>/publish",
    methods=["POST"],
)
@active_jwt_required
@workflow_admin_required
def publish_workflow_version_route(version_id):

    payload = request.get_json(silent=True)

    return change_workflow_lifecycle(
        version_id,
        payload,
        publish_workflow_version,
        user_id=int(get_jwt_identity()),
    )


@routes_blueprint.route(
    "/workflow-versions/<int:version_id>/retire",
    methods=["POST"],
)
@active_jwt_required
@workflow_admin_required
def retire_workflow_version_route(version_id):

    payload = request.get_json(silent=True)

    return change_workflow_lifecycle(
        version_id,
        payload,
        retire_workflow_version,
        user_id=int(get_jwt_identity()),
    )


@routes_blueprint.route(
    "/workflows",
    methods=["GET"],
)
@active_jwt_required
def get_workflow_catalog_route():

    return get_workflow_catalog(
        int(get_jwt_identity())
    )


@routes_blueprint.route(
    "/workflow-versions/<int:version_id>/graph",
    methods=["GET"],
)
@active_jwt_required
def get_workflow_graph_route(version_id):

    return get_workflow_graph(
        version_id,
        int(get_jwt_identity()),
    )


@routes_blueprint.route(
    "/cases/<int:case_id>/allowed-transitions",
    methods=["GET"],
)
@active_jwt_required
def get_allowed_transitions_route(case_id):

    return get_allowed_transitions(
        case_id,
        int(get_jwt_identity()),
    )

@routes_blueprint.route(
    "/reports/workflow-versions/<int:version_id>/snapshot",
    methods=["GET"],
)
@active_jwt_required
@workflow_admin_required
def get_operational_snapshot_route(version_id):

    return get_operational_snapshot(version_id)


@routes_blueprint.route(
    "/reports/workflow-versions/<int:version_id>/performance",
    methods=["GET"],
)
@active_jwt_required
@workflow_admin_required
def get_operational_performance_route(version_id):

    return get_operational_performance(
        version_id,
        request.args.get("start"),
        request.args.get("end"),
    )

@routes_blueprint.route(
    "/reports/workflow-versions/<int:version_id>/rework",
    methods=["GET"],
)
@active_jwt_required
@workflow_admin_required
def get_rework_report_route(version_id):

    return get_rework_report(
        version_id,
        request.args.get("start"),
        request.args.get("end"),
        request.args.getlist("transition_id"),
    )
