"""M5-06 acceptance experiment. Run only against a fresh isolated PostgreSQL DB."""
import secrets
from concurrent.futures import ThreadPoolExecutor
from getpass import getpass
from queue import Queue
from threading import Event

from sqlalchemy import URL, inspect, text
from sqlalchemy.exc import IntegrityError

from app import create_app
from app.extensions.extensions import db, create_access_token
from app.models.models import Workflow
from app.services.workflow_configuration import create_workflow_version
from experiments.validate_m503_workflow_lifecycle import (
    current_revision, prepare_transaction, verify_blocking,
)
from experiments.validate_m504_case_workflows import (
    migrate_up, migrate_down, seed_previous_schema, snapshot, case_links,
)
from experiments.validate_m505_stage_history import (
    history_rows, validate_initialization,
)

DATABASE = "client_intake_workflow_api_test"
ROLE = "client_perf_user"
BASE = "a128c4e05e01"
TARGET = "a131c4e05f01"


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
        if conn.scalar(text("SHOW transaction_isolation")) != "read committed":
            raise RuntimeError("Expected READ COMMITTED isolation")
    if inspect(db.engine).get_table_names(schema="public"):
        raise RuntimeError("Expected an empty test database")
    print("PASS: Isolated PostgreSQL database verified")


def audit_rows():
    with db.engine.connect() as conn:
        return conn.execute(text("""
            SELECT log_id, workflow_id, workflow_version_id, user_id, action, created_at
            FROM workflow_audit_log ORDER BY log_id
        """)).all()


def operational_snapshot():
    return snapshot(), case_links(), history_rows()


def validate_migration():
    migrate_up("a125c4e05c01")
    seed = seed_previous_schema()
    migrate_up(BASE)
    # Reuse M5-05 to seed genuine existing stage history before M5-06.
    validate_initialization(seed)
    before = operational_snapshot()
    migrate_up(TARGET)
    assert current_revision() == TARGET
    assert audit_rows() == []
    assert operational_snapshot() == before
    print("PASS: Audit migration applied; existing operational records preserved")

    migrate_down(BASE)
    assert current_revision() == BASE
    assert not inspect(db.engine).has_table("workflow_audit_log")
    assert operational_snapshot() == before
    migrate_up(TARGET)
    assert current_revision() == TARGET
    assert audit_rows() == []
    assert operational_snapshot() == before
    print("PASS: Empty-table downgrade and re-upgrade")
    return seed


def http(client, method, path, token, expected=200, payload=None):
    kwargs = {"headers": {"Authorization": f"Bearer {token}"}}
    if payload is not None:
        kwargs["json"] = payload
    try:
        response = client.open(path, method=method, **kwargs)
        assert response.status_code == expected, (method, path, response.status_code, response.get_json())
        return response.get_json()
    finally:
        db.session.remove()


def configure_business(client, token, seed, key, name, stages, edges):
    actor = seed["actor_id"]
    before = audit_rows()
    workflow_id = http(client, "POST", "/workflows", token, 201, {
        "workflow_key": key, "workflow_name": name,
    })["workflow_id"]
    version = http(client, "POST", f"/workflows/{workflow_id}/versions", token, 201, {})
    version_id = version["workflow_version_id"]
    assert version["version_number"] == 1 and version["status"] == "draft"
    base = f"/workflow-versions/{version_id}"
    payload = {
        "stages": [
            {"stage_key": stage, "stage_name": stage.replace("_", " ").title(),
             "is_initial": i == 0, "is_terminal": i == len(stages) - 1}
            for i, stage in enumerate(stages)
        ],
        "transitions": [{"from_stage_key": a, "to_stage_key": b} for a, b in edges],
    }
    http(client, "PUT", f"{base}/graph", token, 200, payload)
    assert http(client, "POST", f"{base}/publish", token, 200, {})["status"] == "published"
    graph = http(client, "GET", f"{base}/graph", token)
    assert graph["status"] == "published"
    assert {s["stage_key"] for s in graph["stages"]} == set(stages)
    assert {(t["from_stage_key"], t["to_stage_key"]) for t in graph["transitions"]} == set(edges)

    case = http(client, "POST", "/cases", token, 201, {
        "case_type": name, "case_status": "open", "client_id": seed["client_id"],
        "workflow_version_id": version_id, "assigned_user_ids": [seed["recipient_id"]],
    })
    case_path = f"/cases/{case['case_id']}"
    # Complete the straight-through path; the second graph also permits rework.
    for next_key in stages[1:]:
        state = http(client, "GET", f"{case_path}/allowed-transitions", token)
        destination = next(s for s in state["allowed_next_stages"] if s["stage_key"] == next_key)
        updated = http(client, "PATCH", f"{case_path}/transition", token, 200, {
            "expected_stage_id": state["current_stage_id"],
            "expected_history_id": state["latest_history_id"],
            "to_stage_id": destination["stage_id"],
        })
        assert updated["current_stage_id"] == destination["stage_id"]
        assert updated["latest_history_id"] != state["latest_history_id"]
    assert http(client, "GET", f"{case_path}/allowed-transitions", token)["allowed_next_stages"] == []
    assert http(client, "POST", f"{base}/retire", token, 200, {})["status"] == "retired"

    after = audit_rows()
    assert after[:len(before)] == before
    logs = after[len(before):]
    assert [r.action for r in logs] == [
        "workflow_created", "workflow_version_created", "workflow_graph_replaced",
        "workflow_version_published", "workflow_version_retired",
    ]
    assert (logs[0].workflow_id, logs[0].workflow_version_id) == (workflow_id, None)
    assert all((r.workflow_id, r.workflow_version_id) == (None, version_id) for r in logs[1:])
    assert all(r.user_id == actor and r.created_at is not None for r in logs)
    print(f"PASS: {name} configured and completed through HTTP; five audit actions persisted")
    return workflow_id, version_id


def validate_constraint(workflow_id, version_id, actor):
    before = audit_rows()
    for workflow, version in [(None, None), (workflow_id, version_id)]:
        try:
            with db.engine.begin() as conn:
                conn.execute(text("""
                    INSERT INTO workflow_audit_log
                        (workflow_id, workflow_version_id, user_id, action, created_at)
                    VALUES (:workflow, :version, :actor, 'synthetic_invalid',
                            CURRENT_TIMESTAMP AT TIME ZONE 'UTC')
                """), {"workflow": workflow, "version": version, "actor": actor})
        except IntegrityError as exc:
            assert exc.orig.pgcode == "23514"
            assert exc.orig.diag.constraint_name == "ck_workflow_audit_target"
        else:
            raise AssertionError("Invalid audit target unexpectedly accepted")
    assert audit_rows() == before
    print("PASS: PostgreSQL rejected both invalid audit target combinations")


def version_worker(app, workflow_id, actor, ready, release=None):
    with app.app_context():
        try:
            pid = prepare_transaction()
            if release is not None:
                db.session.scalar(db.select(Workflow).where(
                    Workflow.workflow_id == workflow_id
                ).with_for_update())
            ready.put(pid)
            if release is not None and not release.wait(timeout=15):
                raise TimeoutError("Version allocation release timeout")
            result = create_workflow_version(workflow_id, {}, user_id=actor)
            assert not db.session().in_transaction()
            return result
        finally:
            db.session.remove()


def validate_concurrency(app, workflow_id, actor):
    before = audit_rows()
    first_ready, second_ready, release = Queue(), Queue(), Event()
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(version_worker, app, workflow_id, actor, first_ready, release)
        try:
            holder = first_ready.get(timeout=5)
            second = pool.submit(version_worker, app, workflow_id, actor, second_ready)
            waiter = second_ready.get(timeout=5)
            assert holder != waiter
            verify_blocking(holder, waiter)
        finally:
            release.set()
        a, status_a = first.result(timeout=30)
        b, status_b = second.result(timeout=30)
    assert status_a == status_b == 201
    assert [a["version_number"], b["version_number"]] == [2, 3]
    assert a["status"] == b["status"] == "draft"
    with db.engine.connect() as conn:
        rows = conn.execute(text("""
            SELECT version_number, status FROM workflow_versions
            WHERE workflow_id = :id ORDER BY version_number
        """), {"id": workflow_id}).all()
    assert [tuple(row) for row in rows] == [(1, "retired"), (2, "draft"), (3, "draft")]
    after = audit_rows()
    assert after[:len(before)] == before
    logs = after[len(before):]
    assert len(logs) == 2
    assert {r.workflow_version_id for r in logs} == {a["workflow_version_id"], b["workflow_version_id"]}
    assert all(r.action == "workflow_version_created" and r.user_id == actor and r.workflow_id is None for r in logs)
    print("PASS: Concurrent version allocation committed distinct drafts V2 and V3 with audit records")


def validate_downgrade_guard():
    before = audit_rows()
    original = operational_snapshot()
    try:
        migrate_down(BASE)
    except RuntimeError as exc:
        assert "contains administrative records" in str(exc)
    else:
        raise AssertionError("Populated audit downgrade unexpectedly succeeded")
    assert current_revision() == TARGET
    assert audit_rows() == before
    assert operational_snapshot() == original
    print("PASS: Populated audit downgrade rejected; all records preserved")


def main():
    if not __debug__:
        raise RuntimeError("Validation requires Python assertions")
    app = build_app()
    with app.app_context():
        verify_database()
        seed = validate_migration()
        token = create_access_token(identity=str(seed["actor_id"]))
        client = app.test_client()
        configure_business(client, token, seed, "demo_immigration", "Immigration",
                           ["intake", "review", "closed"],
                           [("intake", "review"), ("review", "closed")])
        workflow_id, version_id = configure_business(
            client, token, seed, "demo_software", "Software Delivery",
            ["discovery", "development", "qa", "delivered"],
            [("discovery", "development"), ("development", "qa"),
             ("qa", "development"), ("qa", "delivered")],
        )
        assert len(audit_rows()) == 10
        validate_constraint(workflow_id, version_id, seed["actor_id"])
        validate_concurrency(app, workflow_id, seed["actor_id"])
        assert len(audit_rows()) == 12
        validate_downgrade_guard()
        print("PASS: M5-06 PostgreSQL validation completed")


if __name__ == "__main__":
    main()
