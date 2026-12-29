
import pytest

from app.extensions.extensions import db

from app.models.models import (
    Case,
    Notification,
    Workflow,
    WorkflowVersion,
    WorkflowStage,
    WorkflowTransition,
    CaseStageHistory,
    AuditLog
)

from app.services import cases as case_service
from datetime import datetime, timezone

from app.services.workflow_lifecycle import (
    publish_workflow_version,
    retire_workflow_version,
)

from sqlalchemy import event


@pytest.fixture()
def workflow_filter_data(
    creation_data,
    published_case_version,
):

    version_1 = published_case_version["version_id"]
    stage_1 = published_case_version["initial_stage_id"]

    review_stage = (
        published_case_version["review_stage_id"]
    )

    original = db.session.get(
        WorkflowVersion,
        version_1,
    )

    version = WorkflowVersion(
        workflow_id=original.workflow_id,
        version_number=2,
    )

    db.session.add(version)
    db.session.flush()

    version_2 = version.workflow_version_id

    initial = WorkflowStage(
        workflow_version_id=version_2,
        stage_key="discovery",
        stage_name="Updated discovery",
        is_initial=True,
    )

    terminal = WorkflowStage(
        workflow_version_id=version_2,
        stage_key="delivered",
        stage_name="Delivered",
        is_terminal=True,
    )

    db.session.add_all([initial, terminal])
    db.session.flush()

    stage_2 = initial.stage_id

    db.session.add(
        WorkflowTransition(
            workflow_version_id=version_2,
            from_stage_id=stage_2,
            to_stage_id=terminal.stage_id,
        )
    )

    db.session.commit()

    publish_workflow_version(version_2)

    case_ids = {}

    records = [
        ("A", version_1, stage_1, "discovery", "open", False),
        ("B", version_1, stage_1, "discovery", "closed", False),
        ("C", version_1, review_stage, "review", "open", False),
        ("D", version_2, stage_2, "discovery", "open", False),
        ("E", version_1, stage_1, "discovery", "open", True),
        ("L", None, None, "intake", "open", False),
    ]

    for key, version_id, stage_id, stage, status, deleted in records:

        case = Case(
            case_type="Software project",
            case_status=status,
            case_stage=stage,
            client_id=creation_data["payload"]["client_id"],
            workflow_version_id=version_id,
            current_stage_id=stage_id,
            is_deleted=deleted,
            created_at=datetime(2026, 1, 1),
        )

        db.session.add(case)
        db.session.flush()

        case_ids[key] = case.case_id

    db.session.commit()
    db.session.remove()

    return {
        "version_1": version_1,
        "version_2": version_2,
        "stage_1": stage_1,
        "stage_2": stage_2,
        "cases": case_ids,
    }


@pytest.fixture()
def movement_case(creation_data):

    workflow = Workflow(
        workflow_key="project_operations",
        workflow_name="Project operations",
    )

    db.session.add(workflow)
    db.session.flush()

    version = WorkflowVersion(
        workflow_id=workflow.workflow_id,
        version_number=1,
    )

    db.session.add(version)
    db.session.flush()

    version_id = version.workflow_version_id
    stage_ids = {}

    for key, initial, terminal in [
        ("discovery", True, False),
        ("review", False, False),
        ("edits", False, False),
        ("delivered", False, True),
    ]:

        stage = WorkflowStage(
            workflow_version_id=version_id,
            stage_key=key,
            stage_name=key.capitalize(),
            is_initial=initial,
            is_terminal=terminal,
        )

        db.session.add(stage)
        db.session.flush()

        stage_ids[key] = stage.stage_id

    for source, target in [
        ("discovery", "review"),
        ("review", "edits"),
        ("edits", "review"),
        ("review", "delivered"),
    ]:

        db.session.add(
            WorkflowTransition(
                workflow_version_id=version_id,
                from_stage_id=stage_ids[source],
                to_stage_id=stage_ids[target],
            )
        )

    db.session.commit()

    publish_workflow_version(version_id)

    result, status = case_service.add_case(
        {
            **creation_data["payload"],
            "workflow_version_id": version_id,
        },
        creation_data["actor_id"],
    )

    assert status == 201

    case_id = result["case_id"]

    history = db.session.scalars(
        db.select(CaseStageHistory).where(
            CaseStageHistory.case_id == case_id
        )
    ).one()

    data = {
        "case_id": case_id,
        "version_id": version_id,
        "actor_id": creation_data["actor_id"],
        "recipient_id": creation_data["recipient_id"],
        "history_id": history.history_id,
        "stages": stage_ids,
    }

    db.session.remove()

    return data

@pytest.fixture()
def creation_data(
    admin_user,
    staff_user,
    new_client,
):

    result = {
        "actor_id": admin_user.user_id,
        "recipient_id": staff_user.user_id,
        "payload": {
            "case_type": "Software project",
            "case_status": "open",
            "client_id": new_client.client_id,
            "assigned_user_ids": [
                staff_user.user_id
            ],
        },
    }

    db.session.remove()

    return result


@pytest.fixture()
def published_case_version(app):

    workflow = Workflow(
        workflow_key="software_delivery",
        workflow_name="Software delivery",
    )

    db.session.add(workflow)
    db.session.flush()

    version = WorkflowVersion(
        workflow_id=workflow.workflow_id,
        version_number=1,
    )

    db.session.add(version)
    db.session.flush()

    version_id = version.workflow_version_id

    discovery = WorkflowStage(
        workflow_version_id=version_id,
        stage_key="discovery",
        stage_name="Project discovery",
        is_initial=True,
    )

    review = WorkflowStage(
        workflow_version_id=version_id,
        stage_key="review",
        stage_name="Technical review",
    )

    delivered = WorkflowStage(
        workflow_version_id=version_id,
        stage_key="delivered",
        stage_name="Delivered",
        is_terminal=True,
    )

    db.session.add_all([
        discovery,
        review,
        delivered,
    ])

    db.session.flush()

    for source, target in [
        (discovery, review),
        (review, delivered),
    ]:

        db.session.add(
            WorkflowTransition(
                workflow_version_id=version_id,
                from_stage_id=source.stage_id,
                to_stage_id=target.stage_id,
            )
        )

    result = {
        "version_id": version_id,
        "initial_stage_id": discovery.stage_id,
        "review_stage_id": review.stage_id,
    }

    db.session.commit()

    publish_workflow_version(version_id)

    db.session.remove()

    return result


def move_case(data, **overrides):

    arguments = {
        "case_id": data["case_id"],
        "user_id": data["actor_id"],
        "expected_stage_id": data["stages"]["discovery"],
        "expected_history_id": data["history_id"],
        "to_stage_id": data["stages"]["review"],
    }

    arguments.update(overrides)

    return case_service.transition_case_stage(
        **arguments
    )


def movement_snapshot(case_id):

    case = db.session.get(Case, case_id)

    history = db.session.scalars(
        db.select(CaseStageHistory)
        .where(
            CaseStageHistory.case_id == case_id
        )
        .order_by(CaseStageHistory.history_id)
    ).all()

    audit = db.session.scalars(
        db.select(AuditLog)
        .where(AuditLog.case_id == case_id)
        .order_by(AuditLog.log_id)
    ).all()

    result = {
        "case": (
            case.workflow_version_id,
            case.current_stage_id,
            case.case_stage,
            case.case_status,
            case.updated_by,
            case.updated_at,
            case.is_deleted,
        ),
        "history": [
            (
                h.history_id,
                h.workflow_version_id,
                h.from_stage_id,
                h.to_stage_id,
                h.changed_by,
                h.changed_at,
            )
            for h in history
        ],
        "audit": [
            (
                a.log_id,
                a.action,
                a.old_value,
                a.new_value,
                a.user_id,
                a.created_at,
            )
            for a in audit
        ],
    }

    db.session.remove()

    return result


def test_case_creation_uses_configured_initial_stage(
    creation_data,
    published_case_version,
):

    payload = {
        **creation_data["payload"],
        "workflow_version_id": (
            published_case_version["version_id"]
        ),
    }

    result, status = case_service.add_case(
        payload,
        creation_data["actor_id"],
    )

    assert status == 201

    assert result["workflow_version_id"] == (
        published_case_version["version_id"]
    )

    assert result["current_stage_id"] == (
        published_case_version["initial_stage_id"]
    )

    assert result["case_stage"] == "discovery"

    case_id = result["case_id"]

    db.session.remove()

    persisted = db.session.get(Case, case_id)

    assert persisted.case_type == "Software project"

    assert persisted.workflow_version_id == (
        published_case_version["version_id"]
    )

    assert persisted.current_stage_id == (
        published_case_version["initial_stage_id"]
    )

    assert persisted.case_stage == "discovery"

    assert {
        user.user_id
        for user in persisted.assigned_users
    } == {
        creation_data["recipient_id"]
    }

    notification = db.session.scalars(
        db.select(Notification).where(
            Notification.case_id == case_id,
            Notification.event_type == "case_assigned",
        )
    ).one()

    assert notification.recipient_id == (
        creation_data["recipient_id"]
    )

    assert notification.actor_id == (
        creation_data["actor_id"]
    )

def test_workflow_managed_case_creation_endpoint(
    client,
    admin_token,
    creation_data,
    published_case_version,
):

    response = client.post(
        "/cases",
        json={
            **creation_data["payload"],
            "workflow_version_id": (
                published_case_version["version_id"]
            ),
        },
        headers={
            "Authorization": f"Bearer {admin_token}"
        },
    )

    assert response.status_code == 201

    result = response.get_json()

    assert result["case_stage"] == "discovery"

    assert result["workflow_version_id"] == (
        published_case_version["version_id"]
    )

    assert result["current_stage_id"] == (
        published_case_version["initial_stage_id"]
    )

def test_legacy_creation_remains_supported(
    creation_data,
):

    payload = {
        **creation_data["payload"],
        "case_type": "VAWA",
        "case_stage": "intake",
    }

    result, status = case_service.add_case(
        payload,
        creation_data["actor_id"],
    )

    assert status == 201

    assert result["case_stage"] == "intake"
    assert result["workflow_version_id"] is None
    assert result["current_stage_id"] is None


def test_legacy_creation_still_requires_stage(
    creation_data,
):

    result, status = case_service.add_case(
        creation_data["payload"],
        creation_data["actor_id"],
    )

    assert status == 400

    assert result["error"] == (
        "case_stage is required"
    )

@pytest.mark.parametrize(
    "version_state,expected_status,expected_error",
    [
        (
            "draft",
            409,
            "workflow_version_not_published",
        ),
        (
            "retired",
            409,
            "workflow_version_not_published",
        ),
        (
            "missing",
            404,
            "workflow_version_not_found",
        ),
    ],
)
def test_case_creation_requires_published_version(
    creation_data,
    published_case_version,
    version_state,
    expected_status,
    expected_error,
):

    version_id = published_case_version["version_id"]

    if version_state == "draft":

        # Test setup only: simulate a draft version.

        version = db.session.get(
            WorkflowVersion,
            version_id,
        )

        version.status = "draft"

        db.session.commit()

    elif version_state == "retired":

        retire_workflow_version(version_id)

    else:

        version_id = 2_147_483_647

    result, status = case_service.add_case(
        {
            **creation_data["payload"],
            "workflow_version_id": version_id,
        },
        creation_data["actor_id"],
    )

    assert status == expected_status
    assert result["error"] == expected_error

    assert not db.session().in_transaction()

    assert db.session.query(Case).count() == 0
    assert db.session.query(Notification).count() == 0


@pytest.mark.parametrize(
    "invalid_version_id",
    [
        None,
        True,
        False,
        0,
        -1,
        "1",
        1.5,
        2_147_483_648,
    ],
)
def test_invalid_explicit_version_id_is_rejected(
    creation_data,
    invalid_version_id,
):

    result, status = case_service.add_case(
        {
            **creation_data["payload"],
            "workflow_version_id": invalid_version_id,
        },
        creation_data["actor_id"],
    )

    assert status == 400

    assert result["error"] == (
        "invalid_workflow_version_id"
    )

    assert db.session.query(Case).count() == 0
    assert db.session.query(Notification).count() == 0


@pytest.mark.parametrize(
    "stage_fields",
    [
        {"case_stage": "discovery"},
        {"case_stage": None},
        {"current_stage_id": 1},
        {"current_stage_id": None},
    ],
)
def test_workflow_creation_rejects_stage_override(
    creation_data,
    published_case_version,
    stage_fields,
):

    result, status = case_service.add_case(
        {
            **creation_data["payload"],
            "workflow_version_id": (
                published_case_version["version_id"]
            ),
            **stage_fields,
        },
        creation_data["actor_id"],
    )

    assert status == 400

    assert result["error"] == (
        "workflow_stage_is_server_managed"
    )

    assert db.session.query(Case).count() == 0


def test_legacy_creation_rejects_current_stage_id(
    creation_data,
):

    result, status = case_service.add_case(
        {
            **creation_data["payload"],
            "case_stage": "intake",
            "current_stage_id": 1,
        },
        creation_data["actor_id"],
    )

    assert status == 400

    assert result["error"] == (
        "workflow_stage_is_server_managed"
    )

    assert db.session.query(Case).count() == 0


@pytest.mark.parametrize(
    "configuration",
    ["missing_initial", "multiple_initial"],
)
def test_inconsistent_published_version_is_rejected(
    creation_data,
    published_case_version,
    configuration,
):

    version_id = published_case_version["version_id"]

    if configuration == "missing_initial":

        db.session.execute(
            db.update(WorkflowStage)
            .where(
                WorkflowStage.workflow_version_id
                == version_id
            )
            .values(is_initial=False)
        )

    else:

        db.session.execute(
            db.update(WorkflowStage)
            .where(
                WorkflowStage.stage_id
                == published_case_version["review_stage_id"]
            )
            .values(is_initial=True)
        )

    db.session.commit()

    result, status = case_service.add_case(
        {
            **creation_data["payload"],
            "workflow_version_id": version_id,
        },
        creation_data["actor_id"],
    )

    assert status == 409

    assert result["error"] == (
        "invalid_initial_stage_count"
    )

    assert not db.session().in_transaction()

    assert db.session.query(Case).count() == 0
    assert db.session.query(Notification).count() == 0


def test_workflow_creation_rolls_back_on_notification_failure(
    creation_data,
    published_case_version,
    monkeypatch,
):

    original_create_notification = (
        case_service.create_notification
    )

    def failing_notification(**kwargs):

        original_create_notification(**kwargs)

        db.session.flush()

        raise RuntimeError(
            "Simulated notification failure"
        )

    monkeypatch.setattr(
        case_service,
        "create_notification",
        failing_notification,
    )

    with pytest.raises(
        RuntimeError,
        match="Simulated notification failure",
    ):

        case_service.add_case(
            {
                **creation_data["payload"],
                "workflow_version_id": (
                    published_case_version["version_id"]
                ),
            },
            creation_data["actor_id"],
        )

    assert not db.session().in_transaction()

    db.session.remove()

    assert db.session.query(Case).count() == 0
    assert db.session.query(Notification).count() == 0

    version = db.session.get(
        WorkflowVersion,
        published_case_version["version_id"],
    )

    assert version.status == "published"

    assert db.session.query(
        WorkflowStage
    ).filter_by(
        workflow_version_id=version.workflow_version_id,
    ).count() == 3

@pytest.fixture()
def linked_review_case(
    creation_data,
    published_case_version,
):

    result, status = case_service.add_case(
        {
            **creation_data["payload"],
            "workflow_version_id": (
                published_case_version["version_id"]
            ),
        },
        creation_data["actor_id"],
    )

    assert status == 201

    case_id = result["case_id"]

    # Test setup only: simulate an existing case
    # that has already reached the review stage.

    db.session.execute(
        db.update(Case)
        .where(Case.case_id == case_id)
        .values(
            current_stage_id=(
                published_case_version["review_stage_id"]
            ),
            case_stage="review",
        )
    )

    db.session.commit()
    db.session.remove()

    return {
        "case_id": case_id,
        "actor_id": creation_data["actor_id"],
        "version_id": published_case_version["version_id"],
        "stage_id": published_case_version["review_stage_id"],
    }

@pytest.mark.parametrize(
    "workflow_status",
    ["published", "retired"],
)
def test_legacy_stage_update_rejects_linked_case(
    linked_review_case,
    workflow_status,
):

    data = linked_review_case

    if workflow_status == "retired":

        retire_workflow_version(
            data["version_id"]
        )

    result, status = case_service.edit_case_stage(
        "edits",
        data["case_id"],
        data["actor_id"],
    )

    assert status == 409

    assert result["error"] == (
        "workflow_stage_transition_required"
    )

    assert not db.session().in_transaction()

    db.session.remove()

    persisted = db.session.get(
        Case,
        data["case_id"],
    )

    assert persisted.case_stage == "review"

    assert persisted.current_stage_id == (
        data["stage_id"]
    )

    assert persisted.workflow_version_id == (
        data["version_id"]
    )

    assert db.session.query(
        AuditLog
    ).filter_by(
        case_id=data["case_id"],
    ).count() == 0

def test_legacy_stage_endpoint_rejects_linked_case(
    client,
    admin_token,
    linked_review_case,
):

    data = linked_review_case

    response = client.patch(
        f"/cases/{data['case_id']}/stage",
        json={
            "case_stage": "edits",
        },
        headers={
            "Authorization": f"Bearer {admin_token}"
        },
    )

    assert response.status_code == 409

    assert response.get_json()["error"] == (
        "workflow_stage_transition_required"
    )

    db.session.remove()

    persisted = db.session.get(
        Case,
        data["case_id"],
    )

    assert persisted.case_stage == "review"

    assert persisted.current_stage_id == (
        data["stage_id"]
    )

    assert db.session.query(
        AuditLog
    ).filter_by(
        case_id=data["case_id"],
    ).count() == 0

def test_custom_stage_is_protected_before_legacy_validation(
    creation_data,
    published_case_version,
):

    created, status = case_service.add_case(
        {
            **creation_data["payload"],
            "workflow_version_id": (
                published_case_version["version_id"]
            ),
        },
        creation_data["actor_id"],
    )

    assert status == 201
    assert created["case_stage"] == "discovery"

    result, status = case_service.edit_case_stage(
        "review",
        created["case_id"],
        creation_data["actor_id"],
    )

    assert status == 409

    assert result["error"] == (
        "workflow_stage_transition_required"
    )

    assert not db.session().in_transaction()

def test_unlinked_case_can_use_legacy_stage_update(
    creation_data,
):

    created, status = case_service.add_case(
        {
            **creation_data["payload"],
            "case_type": "VAWA",
            "case_stage": "intake",
        },
        creation_data["actor_id"],
    )

    assert status == 201

    case_id = created["case_id"]

    result, status = case_service.edit_case_stage(
        "document_collection",
        case_id,
        creation_data["actor_id"],
    )

    assert status == 200

    assert result["case_stage"] == (
        "document_collection"
    )

    assert result["workflow_version_id"] is None
    assert result["current_stage_id"] is None

    db.session.remove()

    persisted = db.session.get(Case, case_id)

    assert persisted.case_stage == (
        "document_collection"
    )

    audit = db.session.scalars(
        db.select(AuditLog).where(
            AuditLog.case_id == case_id,
        )
    ).one()

    assert audit.old_value == "intake"
    assert audit.new_value == "document_collection"


@pytest.mark.parametrize(
    "filters,expected_cases",
    [
        (
            {"workflow_version_id": "version_1"},
            {"A", "B", "C"},
        ),
        (
            {"workflow_version_id": "version_2"},
            {"D"},
        ),
        (
            {"current_stage_id": "stage_1"},
            {"A", "B"},
        ),
        (
            {
                "workflow_version_id": "version_1",
                "current_stage_id": "stage_1",
            },
            {"A", "B"},
        ),
        (
            {
                "workflow_version_id": "version_2",
                "current_stage_id": "stage_1",
            },
            set(),
        ),
        (
            {
                "workflow_version_id": "version_1",
                "current_stage_id": "stage_1",
                "case_status": "open",
            },
            {"A"},
        ),
        (
            {"case_stage": "discovery"},
            {"A", "B", "D"},
        ),
        (
            {"case_stage": "intake"},
            {"L"},
        ),
        (
            {"workflow_version_id": "2147483647"},
            set(),
        ),
        (
            {"current_stage_id": "2147483647"},
            set(),
        ),
    ],
)
def test_workflow_filters_return_matching_cases(
    client,
    admin_token,
    workflow_filter_data,
    filters,
    expected_cases,
):

    data = workflow_filter_data

    query = {
        key: data.get(value, value)
        for key, value in filters.items()
    }

    response = client.get(
        "/cases",
        query_string=query,
        headers={
            "Authorization": f"Bearer {admin_token}"
        },
    )

    assert response.status_code == 200

    result = response.get_json()

    expected_ids = {
        data["cases"][key]
        for key in expected_cases
    }

    actual_ids = {
        case["case_id"]
        for case in result["items"]
    }

    assert actual_ids == expected_ids

    assert result["pagination"]["total_items"] == (
        len(expected_ids)
    )

    assert data["cases"]["E"] not in actual_ids

def test_workflow_filter_pagination(
    client,
    admin_token,
    workflow_filter_data,
):

    data = workflow_filter_data

    headers = {
        "Authorization": f"Bearer {admin_token}"
    }

    returned_ids = []

    for page in [1, 2]:

        response = client.get(
            "/cases",
            query_string={
                "workflow_version_id": data["version_1"],
                "current_stage_id": data["stage_1"],
                "limit": 1,
                "page": page,
            },
            headers=headers,
        )

        assert response.status_code == 200

        result = response.get_json()

        assert len(result["items"]) == 1

        assert result["pagination"]["page"] == page

        assert result["pagination"]["total_items"] == 2

        assert result["pagination"]["total_pages"] == 2

        returned_ids.append(
            result["items"][0]["case_id"]
        )

    assert returned_ids == sorted(
        [
            data["cases"]["A"],
            data["cases"]["B"],
        ],
        reverse=True,
    )


@pytest.mark.parametrize(
    "field",
    [
        "workflow_version_id",
        "current_stage_id",
    ],
)
@pytest.mark.parametrize(
    "invalid_value",
    [
        "",
        "0",
        "-1",
        "1.5",
        "abc",
        "2147483648",
        " 1",
        "\u0661",
    ],
)
def test_workflow_filter_rejects_invalid_id(
    client,
    admin_token,
    field,
    invalid_value,
):

    response = client.get(
        "/cases",
        query_string={
            field: invalid_value,
        },
        headers={
            "Authorization": f"Bearer {admin_token}"
        },
    )

    assert response.status_code == 400

    assert response.get_json()["error"] == (
        f"invalid_{field}"
    )


def test_workflow_creation_records_initialization(
    creation_data,
    published_case_version,
):

    started_at = datetime.now(
        timezone.utc
    ).replace(tzinfo=None)

    result, status = case_service.add_case(
        {
            **creation_data["payload"],
            "workflow_version_id": (
                published_case_version["version_id"]
            ),
        },
        creation_data["actor_id"],
    )

    finished_at = datetime.now(
        timezone.utc
    ).replace(tzinfo=None)

    assert status == 201

    case_id = result["case_id"]

    db.session.remove()

    history = db.session.scalars(
        db.select(CaseStageHistory).where(
            CaseStageHistory.case_id == case_id
        )
    ).one()

    assert history.workflow_version_id == (
        published_case_version["version_id"]
    )

    assert history.from_stage_id is None

    assert history.to_stage_id == (
        published_case_version["initial_stage_id"]
    )

    assert history.changed_by == (
        creation_data["actor_id"]
    )

    assert (
        started_at
        <= history.changed_at
        <= finished_at
    )

    persisted = db.session.get(Case, case_id)

    assert persisted.current_stage_id == (
        history.to_stage_id
    )

    assert persisted.workflow_version_id == (
        history.workflow_version_id
    )

def test_legacy_creation_does_not_invent_history(
    creation_data,
):

    result, status = case_service.add_case(
        {
            **creation_data["payload"],
            "case_type": "VAWA",
            "case_stage": "intake",
        },
        creation_data["actor_id"],
    )

    assert status == 201

    assert result["workflow_version_id"] is None
    assert result["current_stage_id"] is None

    db.session.remove()

    history_count = db.session.query(
        CaseStageHistory
    ).filter_by(
        case_id=result["case_id"],
    ).count()

    assert history_count == 0

def test_rejected_creation_does_not_create_history(
    creation_data,
    published_case_version,
):

    version_id = published_case_version["version_id"]

    retire_workflow_version(version_id)

    result, status = case_service.add_case(
        {
            **creation_data["payload"],
            "workflow_version_id": version_id,
        },
        creation_data["actor_id"],
    )

    assert status == 409

    assert result["error"] == (
        "workflow_version_not_published"
    )

    assert not db.session().in_transaction()

    assert db.session.query(Case).count() == 0

    assert db.session.query(
        Notification
    ).count() == 0

    assert db.session.query(
        CaseStageHistory
    ).count() == 0

def test_self_assigned_case_still_records_history(
    creation_data,
    published_case_version,
):

    actor_id = creation_data["actor_id"]

    result, status = case_service.add_case(
        {
            **creation_data["payload"],
            "workflow_version_id": (
                published_case_version["version_id"]
            ),
            "assigned_user_ids": [actor_id],
        },
        actor_id,
    )

    assert status == 201

    db.session.remove()

    case_id = result["case_id"]

    history = db.session.scalars(
        db.select(CaseStageHistory).where(
            CaseStageHistory.case_id == case_id
        )
    ).one()

    assert history.changed_by == actor_id
    assert history.from_stage_id is None

    assert history.to_stage_id == (
        published_case_version["initial_stage_id"]
    )

    assert db.session.query(
        Notification
    ).filter_by(
        case_id=case_id,
    ).count() == 0

def test_initialization_failure_rolls_back_entire_case(
    creation_data,
    published_case_version,
):

    session = db.session()

    failure_observed = []

    def fail_after_history_flush(
        session,
        flush_context,
    ):

        history_records = [
            obj
            for obj in session.new
            if isinstance(obj, CaseStageHistory)
        ]

        if not history_records:
            return

        history = history_records[0]

        connection = session.connection()

        assert history.history_id is not None

        for table in (
            "cases",
            "users_cases",
            "notifications",
            "case_stage_history",
        ):

            count = connection.execute(
                db.text(
                    f"SELECT COUNT(*) FROM {table}"
                )
            ).scalar_one()

            assert count == 1, table

        failure_observed.append(True)

        raise RuntimeError(
            "Simulated failure after history flush"
        )

    event.listen(
        session,
        "after_flush",
        fail_after_history_flush,
    )

    try:

        with pytest.raises(
            RuntimeError,
            match="Simulated failure after history flush",
        ):

            case_service.add_case(
                {
                    **creation_data["payload"],
                    "workflow_version_id": (
                        published_case_version["version_id"]
                    ),
                },
                creation_data["actor_id"],
            )

    finally:

        event.remove(
            session,
            "after_flush",
            fail_after_history_flush,
        )

    assert failure_observed == [True]

    assert not db.session().in_transaction()

    db.session.remove()

    assert db.session.query(Case).count() == 0

    assert db.session.query(
        Notification
    ).count() == 0

    assert db.session.query(
        CaseStageHistory
    ).count() == 0

    assignment_count = db.session.execute(
        db.text(
            "SELECT COUNT(*) FROM users_cases"
        )
    ).scalar_one()

    assert assignment_count == 0

    version = db.session.get(
        WorkflowVersion,
        published_case_version["version_id"],
    )

    assert version.status == "published"

    assert db.session.query(
        WorkflowStage
    ).filter_by(
        workflow_version_id=version.workflow_version_id,
    ).count() == 3

def test_transition_updates_case_history_and_audit(
    movement_case,
):

    data = movement_case
    before = movement_snapshot(data["case_id"])

    result, status = move_case(data)

    assert status == 200

    assert result["current_stage_id"] == (
        data["stages"]["review"]
    )

    assert result["case_stage"] == "review"

    assert result["workflow_version_id"] == (
        data["version_id"]
    )

    assert result["case_status"] == "open"

    assert not db.session().in_transaction()

    after = movement_snapshot(data["case_id"])

    assert len(after["history"]) == 2
    assert len(after["audit"]) == 1

    assert after["history"][0] == (
        before["history"][0]
    )

    latest = after["history"][-1]

    assert latest[0] == result["latest_history_id"]
    assert latest[0] != data["history_id"]
    assert latest[1] == data["version_id"]
    assert latest[2] == data["stages"]["discovery"]
    assert latest[3] == data["stages"]["review"]
    assert latest[4] == data["actor_id"]

    assert after["case"][1] == (
        data["stages"]["review"]
    )

    assert after["case"][2] == "review"
    assert after["case"][4] == data["actor_id"]

    audit = after["audit"][0]

    assert audit[1] == "case_stage_changed"
    assert audit[2] == "discovery"
    assert audit[3] == "review"
    assert audit[4] == data["actor_id"]


@pytest.mark.parametrize(
    "scenario",
    ["assigned_staff", "retired_version"],
)
def test_eligible_case_movement(
    movement_case,
    scenario,
):

    data = movement_case
    actor_id = data["actor_id"]

    if scenario == "assigned_staff":

        actor_id = data["recipient_id"]

    else:

        retire_workflow_version(
            data["version_id"]
        )

    result, status = move_case(
        data,
        user_id=actor_id,
    )

    assert status == 200

    after = movement_snapshot(data["case_id"])

    assert after["history"][-1][4] == actor_id
    assert after["audit"][-1][4] == actor_id
    assert after["case"][4] == actor_id

    assert result["current_stage_id"] == (
        data["stages"]["review"]
    )

@pytest.mark.parametrize(
    "scenario",
    ["stale_stage", "stale_history"],
)
def test_stale_transition_preserves_state(
    movement_case,
    scenario,
):

    data = movement_case

    before = movement_snapshot(data["case_id"])

    overrides = (
        {"expected_stage_id": data["stages"]["edits"]}
        if scenario == "stale_stage"
        else {"expected_history_id": None}
    )

    result, status = move_case(
        data,
        **overrides,
    )

    assert status == 409
    assert result["error"] == "stale_case_stage"

    assert not db.session().in_transaction()

    assert movement_snapshot(
        data["case_id"]
    ) == before

@pytest.mark.parametrize(
    "destination",
    ["delivered", "discovery", "missing"],
)
def test_invalid_workflow_transition_is_rejected(
    movement_case,
    destination,
):

    data = movement_case

    before = movement_snapshot(data["case_id"])

    stage_id = data["stages"].get(
        destination,
        2_147_483_647,
    )

    result, status = move_case(
        data,
        to_stage_id=stage_id,
    )

    assert status == 409

    assert result["error"] == (
        "workflow_transition_not_allowed"
    )

    assert not db.session().in_transaction()

    assert movement_snapshot(
        data["case_id"]
    ) == before

def test_aba_transition_rejects_old_history_token(
    movement_case,
):

    data = movement_case
    stages = data["stages"]

    # Discovery -> Review

    first, status = move_case(data)

    assert status == 200

    original_token = first["latest_history_id"]

    # Another employee: Review -> Edits

    second, status = move_case(
        data,
        expected_stage_id=stages["review"],
        expected_history_id=original_token,
        to_stage_id=stages["edits"],
    )

    assert status == 200

    # Another employee: Edits -> Review

    third, status = move_case(
        data,
        expected_stage_id=stages["edits"],
        expected_history_id=second["latest_history_id"],
        to_stage_id=stages["review"],
    )

    assert status == 200

    assert third["current_stage_id"] == (
        stages["review"]
    )

    assert third["latest_history_id"] != original_token

    before = movement_snapshot(data["case_id"])

    # Original employee submits their outdated request.

    result, status = move_case(
        data,
        expected_stage_id=stages["review"],
        expected_history_id=original_token,
        to_stage_id=stages["delivered"],
    )

    assert status == 409
    assert result["error"] == "stale_case_stage"

    assert not db.session().in_transaction()

    assert movement_snapshot(
        data["case_id"]
    ) == before

    assert len(before["history"]) == 4
    assert len(before["audit"]) == 3


def test_first_migrated_case_movement(
    movement_case,
):

    data = movement_case

    # Test setup only:
    # Simulate a case migrated before history tracking.

    db.session.execute(
        db.delete(CaseStageHistory).where(
            CaseStageHistory.case_id == data["case_id"]
        )
    )

    db.session.commit()
    db.session.remove()

    result, status = move_case(
        data,
        expected_history_id=None,
    )

    assert status == 200

    after = movement_snapshot(data["case_id"])

    assert len(after["history"]) == 1

    history = after["history"][0]

    assert history[2] == data["stages"]["discovery"]
    assert history[3] == data["stages"]["review"]

    assert result["latest_history_id"] == history[0]

    assert len(after["audit"]) == 1


@pytest.mark.parametrize(
    "scenario,expected_status,expected_error",
    [
        ("unassigned", 403, "case_transition_forbidden"),
        ("inactive", 403, "user_not_active"),
        ("missing", 404, "user_not_found"),
    ],
)
def test_unauthorized_movement_is_rejected(
    movement_case,
    second_staff_user,
    inactive_user,
    scenario,
    expected_status,
    expected_error,
):

    data = movement_case

    actors = {
        "unassigned": second_staff_user.user_id,
        "inactive": inactive_user.user_id,
        "missing": 2_147_483_647,
    }

    actor_id = actors[scenario]

    before = movement_snapshot(data["case_id"])

    result, status = move_case(
        data,
        user_id=actor_id,
    )

    assert status == expected_status
    assert result["error"] == expected_error

    assert not db.session().in_transaction()

    assert movement_snapshot(
        data["case_id"]
    ) == before


@pytest.mark.parametrize(
    "scenario,expected_status,expected_error",
    [
        ("deleted", 404, "case_not_found"),
        ("missing", 404, "case_not_found"),
        ("draft", 409, "workflow_version_not_executable"),
        ("unlinked", 409, "case_workflow_not_assigned"),
        ("mirror_drift", 409, "case_stage_inconsistent"),
    ],
)
def test_invalid_case_state_rejects_movement(
    movement_case,
    scenario,
    expected_status,
    expected_error,
):

    data = movement_case

    case = db.session.get(
        Case,
        data["case_id"],
    )

    requested_case_id = data["case_id"]

    # Direct modifications simulate invalid or
    # historical persisted states for testing.

    if scenario == "deleted":

        case.is_deleted = True

    elif scenario == "missing":

        requested_case_id = 2_147_483_647

    elif scenario == "draft":

        version = db.session.get(
            WorkflowVersion,
            data["version_id"],
        )

        version.status = "draft"

    elif scenario == "unlinked":

        db.session.execute(
            db.delete(CaseStageHistory).where(
                CaseStageHistory.case_id == data["case_id"]
            )
        )

        case.workflow_version_id = None
        case.current_stage_id = None

    elif scenario == "mirror_drift":

        case.case_stage = "edits"

    db.session.commit()
    db.session.remove()

    before = movement_snapshot(data["case_id"])

    result, status = move_case(
        data,
        case_id=requested_case_id,
    )

    assert status == expected_status
    assert result["error"] == expected_error

    assert not db.session().in_transaction()

    assert movement_snapshot(
        data["case_id"]
    ) == before



@pytest.mark.parametrize(
    "overrides",
    [
        {"expected_stage_id": None},
        {"expected_stage_id": True},
        {"expected_history_id": False},
        {"to_stage_id": "2"},
        {"to_stage_id": 2_147_483_648},
    ],
)
def test_transition_rejects_invalid_identifiers(
    movement_case,
    overrides,
):

    data = movement_case

    before = movement_snapshot(data["case_id"])

    result, status = move_case(
        data,
        **overrides,
    )

    assert status == 400

    assert result["error"] == (
        "invalid_transition_input"
    )

    assert not db.session().in_transaction()

    assert movement_snapshot(
        data["case_id"]
    ) == before


def test_transition_failure_rolls_back_all_changes(
    movement_case,
):

    data = movement_case

    before = movement_snapshot(data["case_id"])

    session = db.session()
    failure_observed = []

    def fail_after_movement_flush(
        session,
        flush_context,
    ):

        events = [
            obj
            for obj in session.new
            if isinstance(obj, CaseStageHistory)
        ]

        if not events:
            return

        connection = session.connection()

        persisted = connection.execute(
            db.text("""
                SELECT current_stage_id, case_stage
                FROM cases
                WHERE case_id = :case_id
            """),
            {"case_id": data["case_id"]},
        ).one()

        assert persisted.current_stage_id == (
            data["stages"]["review"]
        )

        assert persisted.case_stage == "review"

        history_count = connection.execute(
            db.text("""
                SELECT COUNT(*)
                FROM case_stage_history
                WHERE case_id = :case_id
            """),
            {"case_id": data["case_id"]},
        ).scalar_one()

        assert history_count == 2

        audit_count = connection.execute(
            db.text("""
                SELECT COUNT(*)
                FROM audit_log
                WHERE case_id = :case_id
            """),
            {"case_id": data["case_id"]},
        ).scalar_one()

        assert audit_count == 1

        failure_observed.append(True)

        raise RuntimeError(
            "Simulated failure after movement flush"
        )

    event.listen(
        session,
        "after_flush",
        fail_after_movement_flush,
    )

    try:

        with pytest.raises(
            RuntimeError,
            match="Simulated failure after movement flush",
        ):

            move_case(data)

    finally:

        event.remove(
            session,
            "after_flush",
            fail_after_movement_flush,
        )

    assert failure_observed == [True]

    assert not db.session().in_transaction()

    assert movement_snapshot(
        data["case_id"]
    ) == before

@pytest.mark.parametrize(
    "migrated",
    [False, True],
)
def test_workflow_transition_http_lifecycle(
    client,
    admin_token,
    movement_case,
    migrated,
):

    data = movement_case
    case_id = data["case_id"]
    stages = data["stages"]

    if migrated:

        db.session.execute(
            db.delete(CaseStageHistory).where(
                CaseStageHistory.case_id == case_id
            )
        )

        db.session.commit()
        db.session.remove()

    headers = {
        "Authorization": f"Bearer {admin_token}"
    }

    response = client.get(
        f"/cases/{case_id}",
        headers=headers,
    )

    assert response.status_code == 200

    current = response.get_json()

    assert current["current_stage_id"] == (
        stages["discovery"]
    )

    assert current["latest_history_id"] == (
        None if migrated else data["history_id"]
    )

    response = client.patch(
        f"/cases/{case_id}/transition",
        json={
            "expected_stage_id": (
                current["current_stage_id"]
            ),
            "expected_history_id": (
                current["latest_history_id"]
            ),
            "to_stage_id": stages["review"],
        },
        headers=headers,
    )

    assert response.status_code == 200

    updated = response.get_json()

    assert updated["current_stage_id"] == (
        stages["review"]
    )

    assert updated["case_stage"] == "review"

    assert updated["latest_history_id"] is not None

    assert updated["latest_history_id"] != (
        current["latest_history_id"]
    )

    response = client.get(
        f"/cases/{case_id}",
        headers=headers,
    )

    assert response.status_code == 200

    persisted = response.get_json()

    assert persisted["current_stage_id"] == (
        updated["current_stage_id"]
    )

    assert persisted["latest_history_id"] == (
        updated["latest_history_id"]
    )

@pytest.mark.parametrize(
    "scenario",
    ["missing_token", "invalid_body", "unexpected_field"],
)
def test_transition_endpoint_rejects_invalid_body(
    client,
    admin_token,
    movement_case,
    scenario,
):

    data = movement_case

    before = movement_snapshot(data["case_id"])

    payload = {
        "expected_stage_id": data["stages"]["discovery"],
        "expected_history_id": data["history_id"],
        "to_stage_id": data["stages"]["review"],
    }

    if scenario == "missing_token":

        payload.pop("expected_history_id")

    elif scenario == "invalid_body":

        payload = ["review"]

    elif scenario == "unexpected_field":

        payload["changed_by"] = data["recipient_id"]

    response = client.patch(
        f"/cases/{data['case_id']}/transition",
        json=payload,
        headers={
            "Authorization": f"Bearer {admin_token}"
        },
    )

    assert response.status_code == 400

    assert response.get_json()["error"] == (
        "invalid_transition_input"
    )

    assert movement_snapshot(
        data["case_id"]
    ) == before

def test_transition_endpoint_requires_authentication(
    client,
    movement_case,
):

    data = movement_case

    response = client.patch(
        f"/cases/{data['case_id']}/transition",
        json={
            "expected_stage_id": data["stages"]["discovery"],
            "expected_history_id": data["history_id"],
            "to_stage_id": data["stages"]["review"],
        },
    )

    assert response.status_code == 401

def test_transition_endpoint_rejects_unassigned_staff(
    client,
    staff_token,
    movement_case,
):

    data = movement_case

    case = db.session.get(Case, data["case_id"])

    case.assigned_users.clear()

    db.session.commit()
    db.session.remove()

    before = movement_snapshot(data["case_id"])

    response = client.patch(
        f"/cases/{data['case_id']}/transition",
        json={
            "expected_stage_id": data["stages"]["discovery"],
            "expected_history_id": data["history_id"],
            "to_stage_id": data["stages"]["review"],
        },
        headers={
            "Authorization": f"Bearer {staff_token}"
        },
    )

    assert response.status_code == 403

    assert response.get_json()["error"] == (
        "case_transition_forbidden"
    )

    assert movement_snapshot(
        data["case_id"]
    ) == before

def test_transition_endpoint_returns_stale_conflict(
    client,
    admin_token,
    movement_case,
):

    data = movement_case

    before = movement_snapshot(data["case_id"])

    response = client.patch(
        f"/cases/{data['case_id']}/transition",
        json={
            "expected_stage_id": data["stages"]["discovery"],
            "expected_history_id": None,
            "to_stage_id": data["stages"]["review"],
        },
        headers={
            "Authorization": f"Bearer {admin_token}"
        },
    )

    assert response.status_code == 409

    assert response.get_json()["error"] == (
        "stale_case_stage"
    )

    assert movement_snapshot(
        data["case_id"]
    ) == before

def test_legacy_case_detail_has_null_history_token(
    client,
    admin_token,
    creation_data,
):

    result, status = case_service.add_case(
        {
            **creation_data["payload"],
            "case_type": "VAWA",
            "case_stage": "intake",
        },
        creation_data["actor_id"],
    )

    assert status == 201

    response = client.get(
        f"/cases/{result['case_id']}",
        headers={
            "Authorization": f"Bearer {admin_token}"
        },
    )

    assert response.status_code == 200

    case = response.get_json()

    assert case["workflow_version_id"] is None
    assert case["current_stage_id"] is None
    assert case["latest_history_id"] is None
    assert case["case_stage"] == "intake"
