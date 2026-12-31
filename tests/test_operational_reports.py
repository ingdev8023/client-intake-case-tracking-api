
import pytest

from sqlalchemy import inspect

from app.extensions.extensions import db

from app.models.models import (
    Case,
    Workflow,
    WorkflowVersion,
    WorkflowStage,
    WorkflowTransition,
)

from datetime import datetime

from app.models.models import CaseStageHistory

def auth_headers(token):

    return {"Authorization": f"Bearer {token}"}


def get_report_transition_id(
    data,
    source,
    target,
    status="published",
):

    version_id = data["versions"][status]
    stages = data["stages"][status]

    return db.session.execute(
        db.select(WorkflowTransition.transition_id)
        .where(
            WorkflowTransition.workflow_version_id
            == version_id,

            WorkflowTransition.from_stage_id
            == stages[source],

            WorkflowTransition.to_stage_id
            == stages[target],
        )
    ).scalar_one()


def rework_query(
    transition_ids,
    start="2026-01-03",
    end="2026-01-08",
):

    return [
        ("start", start),
        ("end", end),
        *[
            ("transition_id", transition_id)
            for transition_id in transition_ids
        ],
    ]

@pytest.fixture()
def historical_report_data(
    report_data,
    admin_user,
    new_client,
):

    actor_id = inspect(admin_user).identity[0]
    client_id = inspect(new_client).identity[0]

    version_id = report_data["versions"]["published"]
    stages = report_data["stages"]["published"]

    # Allow a legitimate rework transition.
    db.session.add(
        WorkflowTransition(
            workflow_version_id=version_id,
            from_stage_id=stages["review"],
            to_stage_id=stages["intake"],
        )
    )

    def add_history_case(
        events,
        status="published",
        deleted=False,
    ):

        version = report_data["versions"][status]
        stage_ids = report_data["stages"][status]

        current_key = events[-1][1]

        case = Case(
            client_id=client_id,
            case_type="VAWA",
            case_status="open",
            case_stage=current_key,
            workflow_version_id=version,
            current_stage_id=stage_ids[current_key],
            is_deleted=deleted,
        )

        db.session.add(case)
        db.session.flush()

        for source, target, day in events:

            history = CaseStageHistory(
                case_id=case.case_id,
                workflow_version_id=version,
                from_stage_id=(
                    stage_ids[source]
                    if source is not None
                    else None
                ),
                to_stage_id=stage_ids[target],
                changed_by=actor_id,
                changed_at=datetime(2026, 1, day),
            )

            db.session.add(history)

        db.session.flush()

    # A: Completed in four days.
    add_history_case([
        (None, "intake", 1),
        ("intake", "review", 2),
        ("review", "closed", 5),
    ])

    # B: Completed exactly at the period start.
    # TAT = two days.
    add_history_case([
        (None, "intake", 1),
        ("intake", "review", 2),
        ("review", "closed", 3),
    ])

    # C: Migrated case with no genuine initialization.
    add_history_case([
        ("review", "closed", 4),
    ])

    # D: In progress, with re-entry into Review.
    add_history_case([
        (None, "intake", 1),
        ("intake", "review", 2),
        ("review", "intake", 4),
        ("intake", "review", 6),
    ])

    # E: Completed exactly at the exclusive period end.
    add_history_case([
        (None, "intake", 1),
        ("intake", "review", 7),
        ("review", "closed", 8),
    ])

    # F: Soft-deleted case.
    add_history_case(
        [
            (None, "intake", 1),
            ("intake", "review", 2),
            ("review", "closed", 5),
        ],
        deleted=True,
    )

    # G: Case belonging to another workflow version.
    add_history_case(
        [
            (None, "intake", 1),
            ("intake", "review", 2),
            ("review", "closed", 5),
        ],
        status="retired",
    )

    db.session.commit()
    db.session.remove()

    return report_data


@pytest.fixture()
def report_data(app, new_client):

    client_id = inspect(new_client).identity[0]

    workflow = Workflow(
        workflow_key="reporting_test",
        workflow_name="Reporting Test",
    )

    db.session.add(workflow)
    db.session.flush()

    versions = {}

    for number, status in [
        (1, "published"),
        (2, "retired"),
        (3, "draft"),
    ]:

        version = WorkflowVersion(
            workflow_id=workflow.workflow_id,
            version_number=number,
            status=status,
        )

        db.session.add(version)
        db.session.flush()

        versions[status] = version.workflow_version_id

    stage_ids = {}

    for status in ("published", "retired"):

        version_id = versions[status]

        stages = {}

        for key, name, initial, terminal in [
            ("intake", "Intake", True, False),
            ("review", "Review", False, False),
            ("closed", "Closed", False, True),
        ]:

            stage = WorkflowStage(
                workflow_version_id=version_id,
                stage_key=key,
                stage_name=name,
                is_initial=initial,
                is_terminal=terminal,
            )

            db.session.add(stage)
            stages[key] = stage

        db.session.flush()

        for source, target in [
            ("intake", "review"),
            ("review", "closed"),
        ]:

            db.session.add(
                WorkflowTransition(
                    workflow_version_id=version_id,
                    from_stage_id=stages[source].stage_id,
                    to_stage_id=stages[target].stage_id,
                )
            )

        stage_ids[status] = {
            key: stage.stage_id
            for key, stage in stages.items()
        }

    def add_case(status, stage_key, deleted=False):

        db.session.add(
            Case(
                client_id=client_id,
                case_type="VAWA",
                case_status="open",
                case_stage=stage_key,
                workflow_version_id=versions[status],
                current_stage_id=stage_ids[status][stage_key],
                is_deleted=deleted,
            )
        )

    add_case("published", "intake")
    add_case("published", "intake")
    add_case("published", "closed")

    # Excluded from the report.
    add_case("published", "intake", deleted=True)

    # Belongs to a different version.
    add_case("retired", "intake")

    # Legacy case without workflow assignment.
    db.session.add(
        Case(
            client_id=client_id,
            case_type="VAWA",
            case_status="open",
            case_stage="intake",
            is_deleted=False,
        )
    )

    db.session.commit()
    db.session.remove()

    return {
        "versions": versions,
        "stages": stage_ids,
    }

def test_operational_snapshot(
    client,
    admin_token,
    report_data,
):

    version_id = report_data["versions"]["published"]

    response = client.get(
        f"/reports/workflow-versions/{version_id}/snapshot",
        headers=auth_headers(admin_token),
    )

    assert response.status_code == 200

    result = response.get_json()

    assert result["workflow_version_id"] == version_id

    assert result["total_cases"] == 3
    assert result["work_in_progress"] == 2
    assert result["terminal_cases"] == 1

    stages = {
        stage["stage_key"]: stage
        for stage in result["stages"]
    }

    assert {
        key: stage["case_count"]
        for key, stage in stages.items()
    } == {
        "intake": 2,
        "review": 0,
        "closed": 1,
    }

    assert stages["intake"]["is_terminal"] is False
    assert stages["closed"]["is_terminal"] is True

    assert stages["review"]["stage_id"] == (
        report_data["stages"]["published"]["review"]
    )

    assert stages["review"]["stage_name"] == "Review"

def test_snapshot_with_no_cases(
    client,
    admin_token,
    report_data,
):

    version_id = report_data["versions"]["published"]

    db.session.execute(
        db.update(Case)
        .where(Case.workflow_version_id == version_id)
        .values(is_deleted=True)
    )

    db.session.commit()
    db.session.remove()

    response = client.get(
        f"/reports/workflow-versions/{version_id}/snapshot",
        headers=auth_headers(admin_token),
    )

    assert response.status_code == 200

    result = response.get_json()

    assert result["total_cases"] == 0
    assert result["work_in_progress"] == 0
    assert result["terminal_cases"] == 0

    assert len(result["stages"]) == 3

    assert all(
        stage["case_count"] == 0
        for stage in result["stages"]
    )

def test_snapshot_supports_retired_versions(
    client,
    admin_token,
    report_data,
):

    version_id = report_data["versions"]["retired"]

    response = client.get(
        f"/reports/workflow-versions/{version_id}/snapshot",
        headers=auth_headers(admin_token),
    )

    assert response.status_code == 200

    result = response.get_json()

    assert result["total_cases"] == 1
    assert result["work_in_progress"] == 1
    assert result["terminal_cases"] == 0

@pytest.mark.parametrize(
    "scenario,expected_status,expected_error",
    [
        (
            "draft",
            409,
            "workflow_version_not_executable",
        ),
        (
            "missing",
            404,
            "workflow_version_not_found",
        ),
    ],
)
def test_invalid_reporting_target(
    client,
    admin_token,
    report_data,
    scenario,
    expected_status,
    expected_error,
):

    version_id = (
        report_data["versions"]["draft"]
        if scenario == "draft"
        else 2147483647
    )

    response = client.get(
        f"/reports/workflow-versions/{version_id}/snapshot",
        headers=auth_headers(admin_token),
    )

    assert response.status_code == expected_status

    assert response.get_json()["error"] == expected_error

def test_staff_cannot_access_operational_reports(
    client,
    staff_token,
    report_data,
):

    version_id = report_data["versions"]["published"]

    response = client.get(
        f"/reports/workflow-versions/{version_id}/snapshot",
        headers=auth_headers(staff_token),
    )

    assert response.status_code == 403


def test_operational_reports_require_authentication(
    client,
):

    response = client.get(
        "/reports/workflow-versions/1/snapshot"
    )

    assert response.status_code == 401


def test_historical_throughput_and_tat(
    client,
    admin_token,
    historical_report_data,
):

    version_id = historical_report_data[
        "versions"
    ]["published"]

    response = client.get(
        f"/reports/workflow-versions/{version_id}/performance",
        query_string={
            "start": "2026-01-03",
            "end": "2026-01-08",
        },
        headers=auth_headers(admin_token),
    )

    assert response.status_code == 200

    result = response.get_json()

    assert result["workflow_version_id"] == version_id

    assert result["period"] == {
        "start": "2026-01-03",
        "end": "2026-01-08",
    }

    assert result["throughput"] == 3

    tat = result["turnaround_time"]

    assert tat["measured_cases"] == 2
    assert tat["unknown_cases"] == 1

    assert tat["average_seconds"] == pytest.approx(
        3 * 86400
    )

def test_stage_aging_uses_most_recent_entry(
    client,
    admin_token,
    historical_report_data,
):

    version_id = historical_report_data[
        "versions"
    ]["published"]

    response = client.get(
        f"/reports/workflow-versions/{version_id}/performance",
        query_string={
            "start": "2026-01-03",
            "end": "2026-01-08",
        },
        headers=auth_headers(admin_token),
    )

    assert response.status_code == 200

    result = response.get_json()

    as_of = datetime.fromisoformat(
        result["as_of"].replace("Z", "+00:00")
    )

    assert as_of.utcoffset() is not None
    assert as_of.utcoffset().total_seconds() == 0

    as_of = as_of.replace(tzinfo=None)

    aging = {
        stage["stage_key"]: stage
        for stage in result["stage_aging"]
    }

    assert set(aging) == {"intake", "review"}

    # Two cases from our original fixture.
    # Neither has recorded stage-entry history.
    assert aging["intake"]["case_count"] == 2
    assert aging["intake"]["known_count"] == 0
    assert aging["intake"]["unknown_count"] == 2

    assert aging["intake"]["average_seconds"] is None

    # Case D entered Review again on January 6.
    expected_age = (
        as_of - datetime(2026, 1, 6)
    ).total_seconds()

    assert aging["review"]["case_count"] == 1
    assert aging["review"]["known_count"] == 1
    assert aging["review"]["unknown_count"] == 0

    assert aging["review"]["average_seconds"] == (
        pytest.approx(expected_age, abs=1)
    )

def test_performance_without_completions(
    client,
    admin_token,
    historical_report_data,
):

    version_id = historical_report_data[
        "versions"
    ]["published"]

    response = client.get(
        f"/reports/workflow-versions/{version_id}/performance",
        query_string={
            "start": "2025-01-01",
            "end": "2025-02-01",
        },
        headers=auth_headers(admin_token),
    )

    assert response.status_code == 200

    result = response.get_json()

    assert result["throughput"] == 0

    tat = result["turnaround_time"]

    assert tat["measured_cases"] == 0
    assert tat["unknown_cases"] == 0
    assert tat["average_seconds"] is None

@pytest.mark.parametrize(
    "period",
    [
        {
            "start": "2026-01-03",
        },
        {
            "start": "2026-01-08",
            "end": "2026-01-03",
        },
        {
            "start": "2024-01-01",
            "end": "2026-01-01",
        },
    ],
)
def test_invalid_reporting_period(
    client,
    admin_token,
    report_data,
    period,
):

    version_id = report_data["versions"]["published"]

    response = client.get(
        f"/reports/workflow-versions/{version_id}/performance",
        query_string=period,
        headers=auth_headers(admin_token),
    )

    assert response.status_code == 400

    assert response.get_json()["error"] == (
        "invalid_reporting_period"
    )

@pytest.mark.parametrize(
    "scenario,expected_status,expected_error",
    [
        (
            "draft",
            409,
            "workflow_version_not_executable",
        ),
        (
            "missing",
            404,
            "workflow_version_not_found",
        ),
    ],
)
def test_invalid_performance_reporting_target(
    client,
    admin_token,
    report_data,
    scenario,
    expected_status,
    expected_error,
):

    version_id = (
        report_data["versions"]["draft"]
        if scenario == "draft"
        else 2147483647
    )

    response = client.get(
        f"/reports/workflow-versions/{version_id}/performance",
        query_string={
            "start": "2026-01-03",
            "end": "2026-01-08",
        },
        headers=auth_headers(admin_token),
    )

    assert response.status_code == expected_status

    assert response.get_json()["error"] == expected_error


@pytest.mark.parametrize(
    "authenticated,expected_status",
    [
        (True, 403),
        (False, 401),
    ],
)
def test_performance_report_authorization(
    client,
    staff_token,
    report_data,
    authenticated,
    expected_status,
):

    version_id = report_data["versions"]["published"]

    headers = (
        auth_headers(staff_token)
        if authenticated
        else {}
    )

    response = client.get(
        f"/reports/workflow-versions/{version_id}/performance",
        query_string={
            "start": "2026-01-03",
            "end": "2026-01-08",
        },
        headers=headers,
    )

    assert response.status_code == expected_status

@pytest.mark.parametrize(
    "multiple,expected_count",
    [
        (False, 1),
        (True, 3),
    ],
)
def test_configurable_rework_reporting(
    client,
    admin_token,
    historical_report_data,
    multiple,
    expected_count,
):

    data = historical_report_data
    version_id = data["versions"]["published"]

    rework_id = get_report_transition_id(
        data,
        "review",
        "intake",
    )

    selected = [rework_id]

    if multiple:

        forward_id = get_report_transition_id(
            data,
            "intake",
            "review",
        )

        # Duplicate selections must not inflate the KPI.
        selected.extend([forward_id, forward_id])

    response = client.get(
        f"/reports/workflow-versions/{version_id}/rework",
        query_string=rework_query(selected),
        headers=auth_headers(admin_token),
    )

    assert response.status_code == 200

    result = response.get_json()

    assert result["workflow_version_id"] == version_id

    assert result["period"] == {
        "start": "2026-01-03",
        "end": "2026-01-08",
    }

    assert result["selected_transition_ids"] == (
        sorted(set(selected))
    )

    assert result["total_movements"] == 6

    assert result["rework_movements"] == expected_count

    assert result["rework_rate_percent"] == pytest.approx(
        expected_count / 6 * 100
    )

def test_rework_without_movements(
    client,
    admin_token,
    historical_report_data,
):

    data = historical_report_data
    version_id = data["versions"]["published"]

    transition_id = get_report_transition_id(
        data,
        "review",
        "intake",
    )

    response = client.get(
        f"/reports/workflow-versions/{version_id}/rework",
        query_string=rework_query(
            [transition_id],
            start="2025-01-01",
            end="2025-02-01",
        ),
        headers=auth_headers(admin_token),
    )

    assert response.status_code == 200

    result = response.get_json()

    assert result["total_movements"] == 0
    assert result["rework_movements"] == 0
    assert result["rework_rate_percent"] is None

@pytest.mark.parametrize(
    "scenario",
    [
        "missing_selection",
        "invalid_id",
        "different_version",
    ],
)
def test_invalid_rework_selection(
    client,
    admin_token,
    historical_report_data,
    scenario,
):

    data = historical_report_data
    version_id = data["versions"]["published"]

    if scenario == "missing_selection":

        selected = []

    elif scenario == "invalid_id":

        selected = ["abc"]

    else:

        selected = [
            get_report_transition_id(
                data,
                "intake",
                "review",
                status="retired",
            )
        ]

    response = client.get(
        f"/reports/workflow-versions/{version_id}/rework",
        query_string=rework_query(selected),
        headers=auth_headers(admin_token),
    )

    assert response.status_code == 400

    assert response.get_json()["error"] == (
        "invalid_rework_transitions"
    )

def test_rework_reuses_period_validation(
    client,
    admin_token,
    historical_report_data,
):

    data = historical_report_data
    version_id = data["versions"]["published"]

    transition_id = get_report_transition_id(
        data,
        "review",
        "intake",
    )

    response = client.get(
        f"/reports/workflow-versions/{version_id}/rework",
        query_string=rework_query(
            [transition_id],
            start="2026-01-08",
            end="2026-01-03",
        ),
        headers=auth_headers(admin_token),
    )

    assert response.status_code == 400

    assert response.get_json()["error"] == (
        "invalid_reporting_period"
    )

@pytest.mark.parametrize(
    "scenario,expected_status,expected_error",
    [
        (
            "draft",
            409,
            "workflow_version_not_executable",
        ),
        (
            "missing",
            404,
            "workflow_version_not_found",
        ),
    ],
)
def test_invalid_rework_reporting_target(
    client,
    admin_token,
    historical_report_data,
    scenario,
    expected_status,
    expected_error,
):

    data = historical_report_data

    version_id = (
        data["versions"]["draft"]
        if scenario == "draft"
        else 2147483647
    )

    transition_id = get_report_transition_id(
        data,
        "review",
        "intake",
    )

    response = client.get(
        f"/reports/workflow-versions/{version_id}/rework",
        query_string=rework_query([transition_id]),
        headers=auth_headers(admin_token),
    )

    assert response.status_code == expected_status

    assert response.get_json()["error"] == expected_error


def test_rework_report_authorization(
    client,
    staff_token,
    historical_report_data,
):

    data = historical_report_data
    version_id = data["versions"]["published"]

    transition_id = get_report_transition_id(
        data,
        "review",
        "intake",
    )

    endpoint = f"/reports/workflow-versions/{version_id}/rework"

    query = rework_query([transition_id])

    response = client.get(
        endpoint,
        query_string=query,
        headers=auth_headers(staff_token),
    )

    assert response.status_code == 403

    response = client.get(
        endpoint,
        query_string=query,
    )

    assert response.status_code == 401
