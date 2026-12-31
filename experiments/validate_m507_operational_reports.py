"""M5-07: focused PostgreSQL reporting validation; fresh test DB only."""
import secrets
from datetime import datetime
from getpass import getpass
from math import isclose

from sqlalchemy import URL, inspect, text

from app import create_app
from app.extensions.extensions import db, create_access_token
from app.models.models import (
    Case, CaseStageHistory, Client, User, Workflow, WorkflowVersion,
    WorkflowStage, WorkflowTransition,
)
from experiments.validate_m503_workflow_lifecycle import current_revision
from experiments.validate_m504_case_workflows import migrate_up

DATABASE = "client_intake_operational_reports_test"
ROLE = "client_perf_user"
TARGET = "a131c4e05f01"
PERIOD = {"start": "2026-01-03", "end": "2026-01-08"}
EMPTY_PERIOD = {"start": "2025-01-01", "end": "2025-02-01"}


def build_app():
    return create_app({
        "TESTING": True,
        "SQLALCHEMY_DATABASE_URI": URL.create(
            "postgresql+psycopg2", username=ROLE,
            password=getpass("PostgreSQL test role password: "),
            host="127.0.0.1", port=5432, database=DATABASE,
        ),
        "JWT_SECRET_KEY": secrets.token_hex(32),
    })


def verify_database():
    with db.engine.connect() as conn:
        identity = conn.execute(text("SELECT current_database(), current_user")).one()
        if tuple(identity) != (DATABASE, ROLE):
            raise RuntimeError("Unsafe database connection")
    if inspect(db.engine).get_table_names(schema="public"):
        raise RuntimeError("Expected a fresh empty test database; refusing to reset it")
    print("PASS: Isolated PostgreSQL database verified")


def seed_data():
    # Same logical dataset as tests/test_operational_reports.py.
    users = {}
    for role in ("admin", "staff"):
        user = User(user_name=f"Synthetic {role}", user_email=f"{role}@example.invalid",
                    user_password="synthetic-not-for-login", user_role=role, is_active=True)
        db.session.add(user)
        db.session.flush()
        users[role] = user.user_id
    client = Client(client_first_name="Synthetic", client_lastname="Client",
                    client_phone="0000000000", client_email="client@example.invalid",
                    client_address="Synthetic address", client_date_of_birth=datetime(1990, 1, 1).date())
    db.session.add(client)
    workflow = Workflow(workflow_key="reporting_test", workflow_name="Reporting Test")
    db.session.add(workflow)
    db.session.flush()
    client_id = client.client_id
    versions, stages, edges = {}, {}, {}
    for number, status in enumerate(("published", "retired", "draft"), 1):
        version = WorkflowVersion(workflow_id=workflow.workflow_id, version_number=number, status=status)
        db.session.add(version)
        db.session.flush()
        versions[status] = version.workflow_version_id
        if status == "draft":
            continue
        stages[status], edges[status] = {}, {}
        for key, initial, terminal in [("intake", True, False), ("review", False, False), ("closed", False, True)]:
            stage = WorkflowStage(workflow_version_id=version.workflow_version_id, stage_key=key,
                                  stage_name=key.title(), is_initial=initial, is_terminal=terminal)
            db.session.add(stage)
            db.session.flush()
            stages[status][key] = stage.stage_id
        pairs = [("intake", "review"), ("review", "closed")]
        if status == "published":
            pairs.append(("review", "intake"))
        for source, target in pairs:
            edge = WorkflowTransition(workflow_version_id=version.workflow_version_id,
                                      from_stage_id=stages[status][source], to_stage_id=stages[status][target])
            db.session.add(edge)
            db.session.flush()
            edges[status][source, target] = edge.transition_id

    def add_case(status, stage, deleted=False, events=()):
        case = Case(client_id=client_id, case_type="VAWA", case_status="open", case_stage=stage,
                    workflow_version_id=versions[status] if status else None,
                    current_stage_id=stages[status][stage] if status else None,
                    is_deleted=deleted)
        db.session.add(case)
        db.session.flush()
        for source, target, day in events:
            db.session.add(CaseStageHistory(
                case_id=case.case_id, workflow_version_id=versions[status],
                from_stage_id=stages[status][source] if source is not None else None,
                to_stage_id=stages[status][target], changed_by=users["admin"],
                changed_at=datetime(2026, 1, day),
            ))
        db.session.flush()

    add_case("published", "intake")
    add_case("published", "intake")
    add_case("published", "closed")
    add_case("published", "intake", deleted=True)
    add_case("retired", "intake")
    add_case(None, "intake")

    for events, status, deleted in [
        ([(None, "intake", 1), ("intake", "review", 2), ("review", "closed", 5)], "published", False),
        ([(None, "intake", 1), ("intake", "review", 2), ("review", "closed", 3)], "published", False),
        ([("review", "closed", 4)], "published", False),
        ([(None, "intake", 1), ("intake", "review", 2), ("review", "intake", 4), ("intake", "review", 6)], "published", False),
        ([(None, "intake", 1), ("intake", "review", 7), ("review", "closed", 8)], "published", False),
        ([(None, "intake", 1), ("intake", "review", 2), ("review", "closed", 5)], "published", True),
        ([(None, "intake", 1), ("intake", "review", 2), ("review", "closed", 5)], "retired", False),
    ]:
        add_case(status, events[-1][1], deleted, events)
    db.session.commit()
    db.session.remove()
    print("PASS: Deterministic reporting dataset seeded")
    return users, versions, edges


def get(client, path, token=None, query=None, expected=200):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        response = client.get(path, headers=headers, query_string=query)
        assert response.status_code == expected, (path, response.status_code, response.get_json())
        return response.get_json()
    finally:
        db.session.remove()


def validate_reports(app, users, versions, edges):
    admin = create_access_token(identity=str(users["admin"]))
    staff = create_access_token(identity=str(users["staff"]))
    client = app.test_client()
    version_id = versions["published"]
    base = f"/reports/workflow-versions/{version_id}"
    retired = f"/reports/workflow-versions/{versions['retired']}"
    draft = f"/reports/workflow-versions/{versions['draft']}"

    result = get(client, base + "/snapshot", admin)
    assert (result["total_cases"], result["work_in_progress"], result["terminal_cases"]) == (8, 3, 5), result
    assert {s["stage_key"]: s["case_count"] for s in result["stages"]} == {"intake": 2, "review": 1, "closed": 5}
    result = get(client, retired + "/snapshot", admin)
    assert (result["total_cases"], result["work_in_progress"], result["terminal_cases"]) == (2, 1, 1)
    assert {s["stage_key"]: s["case_count"] for s in result["stages"]} == {"intake": 1, "review": 0, "closed": 1}
    print("PASS: Stage distribution, WIP, terminal inventory and zero-count stage")

    result = get(client, base + "/performance", admin, PERIOD)
    assert result["throughput"] == 3, result
    tat = result["turnaround_time"]
    assert (tat["measured_cases"], tat["unknown_cases"]) == (2, 1), tat
    assert isclose(tat["average_seconds"], 259200, abs_tol=0.001), tat
    print("PASS: Throughput 3; mean TAT 259200 seconds; measured 2, unknown 1")
    aging = {s["stage_key"]: s for s in result["stage_aging"]}
    assert set(aging) == {"intake", "review"}
    intake, review = aging["intake"], aging["review"]
    assert (intake["case_count"], intake["known_count"], intake["unknown_count"], intake["average_seconds"]) == (2, 0, 2, None)
    assert (review["case_count"], review["known_count"], review["unknown_count"]) == (1, 1, 0)
    as_of = datetime.fromisoformat(result["as_of"].replace("Z", "+00:00"))
    assert as_of.utcoffset() is not None and as_of.utcoffset().total_seconds() == 0
    expected_age = (as_of.replace(tzinfo=None) - datetime(2026, 1, 6)).total_seconds()
    assert isclose(review["average_seconds"], expected_age, rel_tol=0, abs_tol=0.001), review
    print("PASS: PostgreSQL stage aging uses most recent entry; missing history remains unknown")

    graph = get(client, f"/workflow-versions/{version_id}/graph", admin)
    discovered = {(t["from_stage_key"], t["to_stage_key"]): t["transition_id"] for t in graph["transitions"]}
    assert discovered == edges["published"], discovered
    rework = discovered["review", "intake"]
    forward = discovered["intake", "review"]
    for selected, expected in [([rework], 1), ([rework, forward, forward], 3)]:
        query = list(PERIOD.items()) + [("transition_id", x) for x in selected]
        result = get(client, base + "/rework", admin, query)
        assert result["selected_transition_ids"] == sorted(set(selected))
        assert (result["total_movements"], result["rework_movements"]) == (6, expected), result
        assert isclose(result["rework_rate_percent"], expected / 6 * 100, abs_tol=0.001)
    print("PASS: Graph discovery and configurable rework: 1/6 and 3/6; duplicates deduplicated")

    result = get(client, base + "/performance", admin, EMPTY_PERIOD)
    assert result["throughput"] == 0
    assert result["turnaround_time"] == {"average_seconds": None, "measured_cases": 0, "unknown_cases": 0}
    result = get(client, base + "/rework", admin, {**EMPTY_PERIOD, "transition_id": rework})
    assert (result["total_movements"], result["rework_movements"], result["rework_rate_percent"]) == (0, 0, None)
    print("PASS: Empty periods return zero counts and null averages/rates")

    query = {**PERIOD, "transition_id": rework}
    for endpoint in ("snapshot", "performance", "rework"):
        get(client, f"{base}/{endpoint}", staff, query, expected=403)
        get(client, f"{base}/{endpoint}", None, query, expected=401)
        get(client, f"{draft}/{endpoint}", admin, query, expected=409)
    invalid = {**PERIOD, "transition_id": edges["retired"]["intake", "review"]}
    error = get(client, base + "/rework", admin, invalid, expected=400)
    assert error["error"] == "invalid_rework_transitions"
    print("PASS: Authentication, reporting authorization and version boundaries")


def main():
    app = build_app()
    with app.app_context():
        verify_database()
        migrate_up(TARGET)
        assert current_revision() == TARGET
        print(f"PASS: Existing Alembic revision {TARGET} applied")
        users, versions, edges = seed_data()
        validate_reports(app, users, versions, edges)
        assert current_revision() == TARGET
        print("PASS: M5-07 PostgreSQL validation completed")


if __name__ == "__main__":
    main()
