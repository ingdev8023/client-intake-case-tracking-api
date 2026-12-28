
import pytest

from app.extensions.extensions import db

from app.models.models import (
    Case,
    Notification,
    Workflow,
    WorkflowVersion,
    WorkflowStage,
    WorkflowTransition,
)

from app.services import cases as case_service
from datetime import datetime

from app.services.workflow_lifecycle import (
    publish_workflow_version,
    retire_workflow_version,
)
from app.models.models import AuditLog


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
