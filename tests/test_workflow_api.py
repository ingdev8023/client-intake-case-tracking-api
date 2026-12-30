import pytest

from app.extensions.extensions import db

from app.models.models import (
    Workflow,
    WorkflowVersion,
)
from app.models.models import (
    WorkflowStage,
    WorkflowTransition,
)

from app.models.models import Case

from sqlalchemy import inspect

from sqlalchemy import event

from app.models.models import WorkflowAuditLog

def auth_headers(token):

    return {
        "Authorization": f"Bearer {token}"
    }


@pytest.fixture()
def workflow_payload():

    return {
        "workflow_key": "software_delivery",
        "workflow_name": "Software Delivery",
    }
def test_admin_can_create_workflow(
    client,
    admin_token,
    workflow_payload,
):

    response = client.post(
        "/workflows",
        json=workflow_payload,
        headers=auth_headers(admin_token),
    )

    assert response.status_code == 201

    result = response.get_json()

    db.session.remove()

    workflow = db.session.get(
        Workflow,
        result["workflow_id"],
    )

    assert workflow is not None

    assert workflow.workflow_key == (
        "software_delivery"
    )

    assert workflow.workflow_name == (
        "Software Delivery"
    )

    assert workflow.created_at is not None

    assert db.session.query(
        WorkflowVersion
    ).count() == 0
def test_duplicate_workflow_key_is_rejected(
    client,
    admin_token,
    workflow_payload,
):

    headers = auth_headers(admin_token)

    first = client.post(
        "/workflows",
        json=workflow_payload,
        headers=headers,
    )

    assert first.status_code == 201

    second = client.post(
        "/workflows",
        json=workflow_payload,
        headers=headers,
    )

    assert second.status_code == 409

    assert second.get_json()["error"] == (
        "workflow_key_exists"
    )

    assert db.session.query(Workflow).count() == 1


@pytest.fixture()
def published_graph(
    client,
    admin_token,
    api_draft,
    graph_payload,
):

    headers = auth_headers(admin_token)
    base = f"/workflow-versions/{api_draft}"

    response = client.put(
        f"{base}/graph",
        json=graph_payload,
        headers=headers,
    )

    assert response.status_code == 200

    response = client.post(
        f"{base}/publish",
        json={},
        headers=headers,
    )

    assert response.status_code == 200

    graph = graph_snapshot(api_draft)

    version = db.session.get(
        WorkflowVersion,
        api_draft,
    )

    result = {
        "workflow_id": version.workflow_id,
        "version_id": api_draft,
        "stages": {
            stage[1]: stage[0]
            for stage in graph["stages"]
        },
    }

    db.session.remove()

    return result



@pytest.fixture()
def operational_case(
    client,
    admin_token,
    staff_user,
    new_client,
    published_graph,
):

    client_id = inspect(new_client).identity[0]
    staff_id = inspect(staff_user).identity[0]

    response = client.post(
        "/cases",
        json={
            "case_type": "Software project",
            "case_status": "open",
            "client_id": client_id,
            "workflow_version_id": (
                published_graph["version_id"]
            ),
            "assigned_user_ids": [
                staff_id,
            ],
        },
        headers=auth_headers(admin_token),
    )

    assert response.status_code == 201

    return {
        **published_graph,
        "case_id": response.get_json()["case_id"],
    }


@pytest.fixture()
def version_catalog(
    client,
    admin_token,
    published_graph,
    graph_payload,
):

    headers = auth_headers(admin_token)

    workflow_id = published_graph["workflow_id"]

    versions = {
        "published": published_graph["version_id"],
    }

    for status in ("draft", "retired"):

        response = client.post(
            f"/workflows/{workflow_id}/versions",
            json={},
            headers=headers,
        )

        assert response.status_code == 201

        version_id = response.get_json()[
            "workflow_version_id"
        ]

        base = f"/workflow-versions/{version_id}"

        response = client.put(
            f"{base}/graph",
            json=graph_payload,
            headers=headers,
        )

        assert response.status_code == 200

        if status == "retired":

            for operation in ("publish", "retire"):

                response = client.post(
                    f"{base}/{operation}",
                    json={},
                    headers=headers,
                )

                assert response.status_code == 200

        versions[status] = version_id

    return {
        "workflow_id": workflow_id,
        "versions": versions,
    }


@pytest.mark.parametrize(
    "overrides",
    [
        {"workflow_key": "Invalid Key"},
        {"workflow_key": "a" * 81},
        {"workflow_name": "   "},
        {"workflow_key": "legacy_case_workflow"},
    ],
)
def test_invalid_workflow_input_is_rejected(
    client,
    admin_token,
    workflow_payload,
    overrides,
):

    response = client.post(
        "/workflows",
        json={
            **workflow_payload,
            **overrides,
        },
        headers=auth_headers(admin_token),
    )

    assert response.status_code == 400

    assert response.get_json()["error"] == (
        "invalid_workflow_input"
    )

    assert db.session.query(Workflow).count() == 0

def test_workflow_versions_are_numbered_automatically(
    client,
    admin_token,
    workflow_payload,
):

    headers = auth_headers(admin_token)

    response = client.post(
        "/workflows",
        json=workflow_payload,
        headers=headers,
    )

    assert response.status_code == 201

    workflow_id = response.get_json()["workflow_id"]

    for expected_number in (1, 2, 3):

        response = client.post(
            f"/workflows/{workflow_id}/versions",
            json={},
            headers=headers,
        )

        assert response.status_code == 201

        result = response.get_json()

        assert result["workflow_id"] == workflow_id

        assert result["version_number"] == (
            expected_number
        )

        assert result["status"] == "draft"

    db.session.remove()

    versions = db.session.scalars(
        db.select(WorkflowVersion)
        .where(
            WorkflowVersion.workflow_id
            == workflow_id
        )
        .order_by(
            WorkflowVersion.version_number
        )
    ).all()

    assert [
        version.version_number
        for version in versions
    ] == [1, 2, 3]

    assert all(
        version.status == "draft"
        for version in versions
    )
def test_cannot_create_version_for_missing_workflow(
    client,
    admin_token,
):

    response = client.post(
        "/workflows/2147483647/versions",
        json={},
        headers=auth_headers(admin_token),
    )

    assert response.status_code == 404

    assert response.get_json()["error"] == (
        "workflow_not_found"
    )

    assert db.session.query(
        WorkflowVersion
    ).count() == 0


def test_version_status_cannot_be_supplied_by_client(
    client,
    admin_token,
    workflow_payload,
):

    headers = auth_headers(admin_token)

    created = client.post(
        "/workflows",
        json=workflow_payload,
        headers=headers,
    )

    assert created.status_code == 201

    workflow_id = created.get_json()["workflow_id"]

    response = client.post(
        f"/workflows/{workflow_id}/versions",
        json={"status": "published"},
        headers=headers,
    )

    assert response.status_code == 400

    assert response.get_json()["error"] == (
        "invalid_workflow_version_input"
    )

    assert db.session.query(
        WorkflowVersion
    ).count() == 0

@pytest.mark.parametrize(
    "endpoint,payload",
    [
        (
            "/workflows",
            {
                "workflow_key": "software_delivery",
                "workflow_name": "Software Delivery",
            },
        ),
        (
            "/workflows/1/versions",
            {},
        ),
    ],
)
def test_staff_cannot_configure_workflows(
    client,
    staff_token,
    endpoint,
    payload,
):

    response = client.post(
        endpoint,
        json=payload,
        headers=auth_headers(staff_token),
    )

    assert response.status_code == 403

    assert db.session.query(Workflow).count() == 0

    assert db.session.query(
        WorkflowVersion
    ).count() == 0


def test_workflow_creation_requires_authentication(
    client,
    workflow_payload,
):

    response = client.post(
        "/workflows",
        json=workflow_payload,
    )

    assert response.status_code == 401

@pytest.fixture()
def api_draft(client, admin_token, workflow_payload):

    headers = auth_headers(admin_token)

    response = client.post(
        "/workflows",
        json=workflow_payload,
        headers=headers,
    )

    assert response.status_code == 201

    workflow_id = response.get_json()["workflow_id"]

    response = client.post(
        f"/workflows/{workflow_id}/versions",
        json={},
        headers=headers,
    )

    assert response.status_code == 201

    return response.get_json()["workflow_version_id"]

@pytest.fixture()
def graph_payload():

    return {
        "stages": [
            {
                "stage_key": "discovery",
                "stage_name": "Discovery",
                "is_initial": True,
                "is_terminal": False,
            },
            {
                "stage_key": "development",
                "stage_name": "Development",
                "is_initial": False,
                "is_terminal": False,
            },
            {
                "stage_key": "delivered",
                "stage_name": "Delivered",
                "is_initial": False,
                "is_terminal": True,
            },
        ],
        "transitions": [
            {
                "from_stage_key": "discovery",
                "to_stage_key": "development",
            },
            {
                "from_stage_key": "development",
                "to_stage_key": "delivered",
            },
        ],
    }

def graph_snapshot(version_id):

    db.session.remove()

    stages = db.session.scalars(
        db.select(WorkflowStage)
        .where(
            WorkflowStage.workflow_version_id
            == version_id
        )
        .order_by(WorkflowStage.stage_id)
    ).all()

    transitions = db.session.scalars(
        db.select(WorkflowTransition)
        .where(
            WorkflowTransition.workflow_version_id
            == version_id
        )
        .order_by(WorkflowTransition.transition_id)
    ).all()

    result = {
        "stages": [
            (
                s.stage_id,
                s.stage_key,
                s.stage_name,
                s.is_initial,
                s.is_terminal,
            )
            for s in stages
        ],
        "transitions": [
            (
                t.from_stage_id,
                t.to_stage_id,
            )
            for t in transitions
        ],
    }

    db.session.remove()

    return result

def test_admin_can_configure_publish_and_retire(
    client,
    admin_token,
    api_draft,
    graph_payload,
):

    headers = auth_headers(admin_token)

    base = f"/workflow-versions/{api_draft}"

    response = client.put(
        f"{base}/graph",
        json=graph_payload,
        headers=headers,
    )

    assert response.status_code == 200

    graph = graph_snapshot(api_draft)

    assert len(graph["stages"]) == 3
    assert len(graph["transitions"]) == 2

    stage_ids = {
        stage[1]: stage[0]
        for stage in graph["stages"]
    }

    assert set(graph["transitions"]) == {
        (
            stage_ids["discovery"],
            stage_ids["development"],
        ),
        (
            stage_ids["development"],
            stage_ids["delivered"],
        ),
    }

    response = client.post(
        f"{base}/publish",
        json={},
        headers=headers,
    )

    assert response.status_code == 200

    assert response.get_json()["status"] == "published"

    db.session.remove()

    version = db.session.get(
        WorkflowVersion,
        api_draft,
    )

    assert version.status == "published"

    response = client.post(
        f"{base}/retire",
        json={},
        headers=headers,
    )

    assert response.status_code == 200

    assert response.get_json()["status"] == "retired"

    assert graph_snapshot(api_draft) == graph

    version = db.session.get(
        WorkflowVersion,
        api_draft,
    )

    assert version.status == "retired"

def test_admin_can_replace_draft_graph(
    client,
    admin_token,
    api_draft,
    graph_payload,
):

    headers = auth_headers(admin_token)

    endpoint = f"/workflow-versions/{api_draft}/graph"

    response = client.put(
        endpoint,
        json=graph_payload,
        headers=headers,
    )

    assert response.status_code == 200

    graph_payload["stages"][1] = {
        "stage_key": "review",
        "stage_name": "Technical Review",
        "is_initial": False,
        "is_terminal": False,
    }

    graph_payload["transitions"] = [
        {
            "from_stage_key": "discovery",
            "to_stage_key": "review",
        },
        {
            "from_stage_key": "review",
            "to_stage_key": "delivered",
        },
    ]

    response = client.put(
        endpoint,
        json=graph_payload,
        headers=headers,
    )

    assert response.status_code == 200

    graph = graph_snapshot(api_draft)

    stage_ids = {
        stage[1]: stage[0]
        for stage in graph["stages"]
    }

    assert set(stage_ids) == {
        "discovery",
        "review",
        "delivered",
    }

    assert set(graph["transitions"]) == {
        (
            stage_ids["discovery"],
            stage_ids["review"],
        ),
        (
            stage_ids["review"],
            stage_ids["delivered"],
        ),
    }

@pytest.mark.parametrize(
    "scenario",
    [
        "duplicate_stage",
        "unknown_stage",
        "self_transition",
        "invalid_marker",
    ],
)
def test_invalid_graph_preserves_previous_configuration(
    client,
    admin_token,
    api_draft,
    graph_payload,
    scenario,
):

    headers = auth_headers(admin_token)

    endpoint = f"/workflow-versions/{api_draft}/graph"

    response = client.put(
        endpoint,
        json=graph_payload,
        headers=headers,
    )

    assert response.status_code == 200

    before = graph_snapshot(api_draft)

    if scenario == "duplicate_stage":

        graph_payload["stages"].append(
            graph_payload["stages"][0].copy()
        )

    elif scenario == "unknown_stage":

        graph_payload["transitions"][0][
            "to_stage_key"
        ] = "nonexistent"

    elif scenario == "self_transition":

        graph_payload["transitions"][0][
            "to_stage_key"
        ] = "discovery"

    elif scenario == "invalid_marker":

        graph_payload["stages"][0][
            "is_initial"
        ] = "true"

    response = client.put(
        endpoint,
        json=graph_payload,
        headers=headers,
    )

    assert response.status_code == 400

    assert response.get_json()["error"] == (
        "invalid_workflow_graph_input"
    )

    assert graph_snapshot(api_draft) == before

@pytest.mark.parametrize(
    "lifecycle_status",
    ["published", "retired"],
)
def test_non_draft_graph_cannot_be_replaced(
    client,
    admin_token,
    api_draft,
    graph_payload,
    lifecycle_status,
):

    headers = auth_headers(admin_token)

    base = f"/workflow-versions/{api_draft}"

    response = client.put(
        f"{base}/graph",
        json=graph_payload,
        headers=headers,
    )

    assert response.status_code == 200

    response = client.post(
        f"{base}/publish",
        json={},
        headers=headers,
    )

    assert response.status_code == 200

    if lifecycle_status == "retired":

        response = client.post(
            f"{base}/retire",
            json={},
            headers=headers,
        )

        assert response.status_code == 200

    before = graph_snapshot(api_draft)

    graph_payload["stages"][1]["stage_name"] = (
        "Modified Development"
    )

    response = client.put(
        f"{base}/graph",
        json=graph_payload,
        headers=headers,
    )

    assert response.status_code == 409

    assert response.get_json()["error"] == (
        "workflow_version_not_editable"
    )

    assert graph_snapshot(api_draft) == before

def test_incomplete_graph_can_be_saved_but_not_published(
    client,
    admin_token,
    api_draft,
    graph_payload,
):

    headers = auth_headers(admin_token)

    base = f"/workflow-versions/{api_draft}"

    graph_payload["transitions"] = []

    response = client.put(
        f"{base}/graph",
        json=graph_payload,
        headers=headers,
    )

    assert response.status_code == 200

    before = graph_snapshot(api_draft)

    response = client.post(
        f"{base}/publish",
        json={},
        headers=headers,
    )

    assert response.status_code == 409

    assert response.get_json()["error"] == (
        "unreachable_stage"
    )

    assert graph_snapshot(api_draft) == before

    version = db.session.get(
        WorkflowVersion,
        api_draft,
    )

    assert version.status == "draft"

def test_cannot_configure_missing_workflow_version(
    client,
    admin_token,
    graph_payload,
):

    response = client.put(
        "/workflow-versions/2147483647/graph",
        json=graph_payload,
        headers=auth_headers(admin_token),
    )

    assert response.status_code == 404

    assert response.get_json()["error"] == (
        "workflow_version_not_found"
    )

@pytest.mark.parametrize(
    "operation,method",
    [
        ("graph", "PUT"),
        ("publish", "POST"),
        ("retire", "POST"),
    ],
)
def test_staff_cannot_modify_workflow_graph_or_lifecycle(
    client,
    staff_token,
    api_draft,
    graph_payload,
    operation,
    method,
):

    payload = (
        graph_payload
        if operation == "graph"
        else {}
    )

    response = client.open(
        f"/workflow-versions/{api_draft}/{operation}",
        method=method,
        json=payload,
        headers=auth_headers(staff_token),
    )

    assert response.status_code == 403

    assert response.get_json()["error"] == (
        "workflow_configuration_forbidden"
    )

    graph = graph_snapshot(api_draft)

    assert graph["stages"] == []
    assert graph["transitions"] == []

    version = db.session.get(
        WorkflowVersion,
        api_draft,
    )

    assert version.status == "draft"

def test_workflow_discovery_respects_user_role(
    client,
    admin_token,
    staff_token,
    version_catalog,
):

    for token, expected_statuses in [
        (admin_token, {"draft", "published", "retired"}),
        (staff_token, {"published"}),
    ]:

        response = client.get(
            "/workflows",
            headers=auth_headers(token),
        )

        assert response.status_code == 200

        workflows = response.get_json()["workflows"]

        assert len(workflows) == 1

        workflow = workflows[0]

        assert workflow["workflow_id"] == (
            version_catalog["workflow_id"]
        )

        assert workflow["workflow_key"] == (
            "software_delivery"
        )

        assert {
            version["status"]
            for version in workflow["versions"]
        } == expected_statuses

        assert {
            version["workflow_version_id"]
            for version in workflow["versions"]
        } == {
            version_catalog["versions"][status]
            for status in expected_statuses
        }


@pytest.mark.parametrize(
    "role,lifecycle_status,expected_status",
    [
        ("admin", "draft", 200),
        ("admin", "retired", 200),
        ("staff", "published", 200),
        ("staff", "draft", 404),
        ("staff", "retired", 404),
    ],
)
def test_workflow_graph_discovery(
    client,
    admin_token,
    staff_token,
    version_catalog,
    role,
    lifecycle_status,
    expected_status,
):

    token = (
        admin_token
        if role == "admin"
        else staff_token
    )

    version_id = version_catalog["versions"][
        lifecycle_status
    ]

    response = client.get(
        f"/workflow-versions/{version_id}/graph",
        headers=auth_headers(token),
    )

    assert response.status_code == expected_status

    if expected_status == 404:

        assert response.get_json()["error"] == (
            "workflow_version_not_found"
        )

        return

    graph = response.get_json()

    assert graph["workflow_version_id"] == version_id
    assert graph["status"] == lifecycle_status

    assert len(graph["stages"]) == 3
    assert len(graph["transitions"]) == 2

    stages = {
        stage["stage_key"]: stage
        for stage in graph["stages"]
    }

    assert stages["discovery"]["is_initial"] is True

    assert stages["delivered"]["is_terminal"] is True

    assert stages["development"]["stage_name"] == (
        "Development"
    )

    assert {
        (
            transition["from_stage_id"],
            transition["to_stage_id"],
        )
        for transition in graph["transitions"]
    } == {
        (
            stages["discovery"]["stage_id"],
            stages["development"]["stage_id"],
        ),
        (
            stages["development"]["stage_id"],
            stages["delivered"]["stage_id"],
        ),
    }

    assert {
        (
            transition["from_stage_key"],
            transition["to_stage_key"],
        )
        for transition in graph["transitions"]
    } == {
        ("discovery", "development"),
        ("development", "delivered"),
    }


@pytest.mark.parametrize(
    "retired",
    [False, True],
)
def test_case_allowed_transitions_follow_current_stage(
    client,
    admin_token,
    staff_token,
    operational_case,
    retired,
):

    data = operational_case
    case_id = data["case_id"]
    stages = data["stages"]

    headers = auth_headers(staff_token)

    if retired:

        response = client.post(
            f"/workflow-versions/{data['version_id']}/retire",
            json={},
            headers=auth_headers(admin_token),
        )

        assert response.status_code == 200

    for current, destination in [
        ("discovery", "development"),
        ("development", "delivered"),
        ("delivered", None),
    ]:

        response = client.get(
            f"/cases/{case_id}/allowed-transitions",
            headers=headers,
        )

        assert response.status_code == 200

        result = response.get_json()

        assert result["case_id"] == case_id

        assert result["workflow_version_id"] == (
            data["version_id"]
        )

        assert result["current_stage_id"] == (
            stages[current]
        )

        detail = client.get(
            f"/cases/{case_id}",
            headers=headers,
        )

        assert detail.status_code == 200

        assert result["latest_history_id"] is not None

        assert result["latest_history_id"] == (
            detail.get_json()["latest_history_id"]
        )

        if destination is None:

            assert result["allowed_next_stages"] == []

            continue

        allowed = result["allowed_next_stages"]

        assert len(allowed) == 1

        assert allowed[0]["stage_id"] == (
            stages[destination]
        )

        assert allowed[0]["stage_key"] == destination

        assert allowed[0]["is_terminal"] == (
            destination == "delivered"
        )

        response = client.patch(
            f"/cases/{case_id}/transition",
            json={
                "expected_stage_id": (
                    result["current_stage_id"]
                ),
                "expected_history_id": (
                    result["latest_history_id"]
                ),
                "to_stage_id": allowed[0]["stage_id"],
            },
            headers=headers,
        )

        assert response.status_code == 200

def test_unassigned_staff_cannot_discover_case_transitions(
    client,
    staff_token,
    operational_case,
):

    case_id = operational_case["case_id"]

    case = db.session.get(Case, case_id)

    case.assigned_users.clear()

    db.session.commit()
    db.session.remove()

    response = client.get(
        f"/cases/{case_id}/allowed-transitions",
        headers=auth_headers(staff_token),
    )

    assert response.status_code == 403

    assert response.get_json()["error"] == (
        "case_transition_forbidden"
    )


@pytest.mark.parametrize(
    "scenario,expected_status,expected_error",
    [
        ("legacy", 409, "case_workflow_not_assigned"),
        ("deleted", 404, "case_not_found"),
    ],
)
def test_ineligible_case_has_no_workflow_transitions(
    client,
    admin_token,
    new_case,
    scenario,
    expected_status,
    expected_error,
):

    case_id = new_case.case_id

    if scenario == "deleted":

        new_case.is_deleted = True

        db.session.commit()

    db.session.remove()

    response = client.get(
        f"/cases/{case_id}/allowed-transitions",
        headers=auth_headers(admin_token),
    )

    assert response.status_code == expected_status

    assert response.get_json()["error"] == (
        expected_error
    )

def test_workflow_discovery_requires_authentication(
    client,
):

    endpoints = [
        "/workflows",
        "/workflow-versions/1/graph",
        "/cases/1/allowed-transitions",
    ]

    for endpoint in endpoints:

        response = client.get(endpoint)

        assert response.status_code == 401

def test_workflow_configuration_is_audited(
    client,
    admin_token,
    admin_user,
    api_draft,
    graph_payload,
):

    actor_id = inspect(admin_user).identity[0]

    headers = auth_headers(admin_token)
    base = f"/workflow-versions/{api_draft}"

    response = client.put(
        f"{base}/graph",
        json=graph_payload,
        headers=headers,
    )

    assert response.status_code == 200

    for operation in ("publish", "retire"):

        response = client.post(
            f"{base}/{operation}",
            json={},
            headers=headers,
        )

        assert response.status_code == 200

    db.session.remove()

    version = db.session.get(
        WorkflowVersion,
        api_draft,
    )

    logs = db.session.scalars(
        db.select(WorkflowAuditLog)
        .order_by(WorkflowAuditLog.log_id)
    ).all()

    assert [log.action for log in logs] == [
        "workflow_created",
        "workflow_version_created",
        "workflow_graph_replaced",
        "workflow_version_published",
        "workflow_version_retired",
    ]

    assert logs[0].workflow_id == version.workflow_id
    assert logs[0].workflow_version_id is None

    for log in logs[1:]:

        assert log.workflow_id is None
        assert log.workflow_version_id == api_draft

    assert all(
        log.user_id == actor_id
        for log in logs
    )

    assert all(
        log.created_at is not None
        for log in logs
    )

def test_rejected_configuration_is_not_audited(
    client,
    admin_token,
    staff_token,
    api_draft,
    graph_payload,
):

    base = f"/workflow-versions/{api_draft}"

    before = db.session.query(
        WorkflowAuditLog
    ).count()

    assert before == 2

    response = client.put(
        f"{base}/graph",
        json=graph_payload,
        headers=auth_headers(staff_token),
    )

    assert response.status_code == 403

    response = client.post(
        f"{base}/publish",
        json={},
        headers=auth_headers(admin_token),
    )

    assert response.status_code == 409

    db.session.remove()

    assert db.session.query(
        WorkflowAuditLog
    ).count() == before

def test_publication_rolls_back_on_audit_failure(
    client,
    admin_token,
    api_draft,
    graph_payload,
):

    headers = auth_headers(admin_token)
    base = f"/workflow-versions/{api_draft}"

    response = client.put(
        f"{base}/graph",
        json=graph_payload,
        headers=headers,
    )

    assert response.status_code == 200

    before = db.session.query(
        WorkflowAuditLog
    ).count()

    db.session.remove()

    def fail_audit_insert(mapper, connection, target):

        if target.action == "workflow_version_published":

            raise RuntimeError(
                "Simulated workflow audit failure"
            )

    event.listen(
        WorkflowAuditLog,
        "before_insert",
        fail_audit_insert,
    )

    try:

        with pytest.raises(
            RuntimeError,
            match="Simulated workflow audit failure",
        ):

            client.post(
                f"{base}/publish",
                json={},
                headers=headers,
            )

    finally:

        event.remove(
            WorkflowAuditLog,
            "before_insert",
            fail_audit_insert,
        )

    db.session.remove()

    version = db.session.get(
        WorkflowVersion,
        api_draft,
    )

    assert version.status == "draft"

    assert db.session.query(
        WorkflowAuditLog
    ).count() == before
