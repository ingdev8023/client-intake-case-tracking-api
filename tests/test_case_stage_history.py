
import pytest

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.extensions.extensions import db
from app.models import models


@pytest.fixture()
def history_data(new_case, admin_user):

    case_id = new_case.case_id
    actor_id = admin_user.user_id

    db.session.commit()

    db.session.execute(
        text("PRAGMA foreign_keys = ON")
    )

    assert db.session.execute(
        text("PRAGMA foreign_keys")
    ).scalar_one() == 1

    workflow = models.Workflow(
        workflow_key="history_operations",
        workflow_name="History operations",
    )

    db.session.add(workflow)
    db.session.flush()

    result = {
        "case_id": case_id,
        "actor_id": actor_id,
    }

    for number in (1, 2):

        version = models.WorkflowVersion(
            workflow_id=workflow.workflow_id,
            version_number=number,
        )

        db.session.add(version)
        db.session.flush()

        initial = models.WorkflowStage(
            workflow_version_id=version.workflow_version_id,
            stage_key="intake",
            stage_name="Intake",
            is_initial=True,
        )

        review = models.WorkflowStage(
            workflow_version_id=version.workflow_version_id,
            stage_key="review",
            stage_name="Review",
        )

        db.session.add_all([initial, review])
        db.session.flush()

        result[f"version_{number}"] = (
            version.workflow_version_id
        )

        result[f"initial_{number}"] = initial.stage_id
        result[f"review_{number}"] = review.stage_id

    case = db.session.get(models.Case, case_id)

    case.workflow_version_id = result["version_1"]
    case.current_stage_id = result["initial_1"]
    case.case_stage = "intake"

    db.session.commit()
    db.session.remove()

    return result



def make_history(data, **overrides):

    values = {
        "case_id": data["case_id"],
        "workflow_version_id": data["version_1"],
        "from_stage_id": data["initial_1"],
        "to_stage_id": data["review_1"],
        "changed_by": data["actor_id"],
    }

    values.update(overrides)

    return models.CaseStageHistory(**values)



def test_history_initialization_can_be_persisted(
    history_data,
):

    data = history_data

    history = make_history(
        data,
        from_stage_id=None,
        to_stage_id=data["initial_1"],
    )

    db.session.add(history)
    db.session.commit()

    history_id = history.history_id

    db.session.remove()

    persisted = db.session.get(
        models.CaseStageHistory,
        history_id,
    )

    assert persisted is not None
    assert persisted.case_id == data["case_id"]
    assert persisted.workflow_version_id == data["version_1"]
    assert persisted.from_stage_id is None
    assert persisted.to_stage_id == data["initial_1"]
    assert persisted.changed_by == data["actor_id"]
    assert persisted.changed_at is not None


def test_history_allows_repeated_movements(
    history_data,
):

    data = history_data

    movements = [
        (data["initial_1"], data["review_1"]),
        (data["review_1"], data["initial_1"]),
        (data["initial_1"], data["review_1"]),
    ]

    for source, target in movements:

        db.session.add(
            make_history(
                data,
                from_stage_id=source,
                to_stage_id=target,
            )
        )

    db.session.commit()
    db.session.remove()

    records = db.session.scalars(
        db.select(models.CaseStageHistory)
        .where(
            models.CaseStageHistory.case_id
            == data["case_id"]
        )
        .order_by(
            models.CaseStageHistory.history_id
        )
    ).all()

    assert [
        (record.from_stage_id, record.to_stage_id)
        for record in records
    ] == movements


@pytest.mark.parametrize(
    "scenario",
    [
        "cross_version_source",
        "cross_version_target",
        "wrong_case_version",
        "missing_case",
        "missing_actor",
        "null_target",
        "null_version",
        "self_transition",
    ],
)
def test_invalid_history_record_is_rejected(
    history_data,
    scenario,
):

    data = history_data

    invalid_values = {
        "cross_version_source": {
            "from_stage_id": data["initial_2"],
        },
        "cross_version_target": {
            "to_stage_id": data["review_2"],
        },
        "wrong_case_version": {
            "workflow_version_id": data["version_2"],
            "from_stage_id": data["initial_2"],
            "to_stage_id": data["review_2"],
        },
        "missing_case": {
            "case_id": 2_147_483_647,
        },
        "missing_actor": {
            "changed_by": 2_147_483_647,
        },
        "null_target": {
            "to_stage_id": None,
        },
        "null_version": {
            "workflow_version_id": None,
        },
        "self_transition": {
            "to_stage_id": data["initial_1"],
        },
    }

    history = make_history(
        data,
        **invalid_values[scenario],
    )

    db.session.add(history)

    with pytest.raises(IntegrityError):

        db.session.commit()

    db.session.rollback()

    assert db.session.query(
        models.CaseStageHistory
    ).count() == 0


def test_case_cannot_have_duplicate_initialization(
    history_data,
):

    data = history_data

    db.session.add(
        make_history(
            data,
            from_stage_id=None,
            to_stage_id=data["initial_1"],
        )
    )

    db.session.commit()

    db.session.add(
        make_history(
            data,
            from_stage_id=None,
            to_stage_id=data["initial_1"],
        )
    )

    with pytest.raises(IntegrityError):

        db.session.commit()

    db.session.rollback()

    assert db.session.query(
        models.CaseStageHistory
    ).count() == 1


def test_case_with_history_cannot_change_version(
    history_data,
):

    data = history_data

    db.session.add(make_history(data))
    db.session.commit()

    case = db.session.get(
        models.Case,
        data["case_id"],
    )

    case.workflow_version_id = data["version_2"]
    case.current_stage_id = data["initial_2"]

    with pytest.raises(IntegrityError):

        db.session.commit()

    db.session.rollback()

    persisted = db.session.get(
        models.Case,
        data["case_id"],
    )

    assert persisted.workflow_version_id == data["version_1"]
    assert persisted.current_stage_id == data["initial_1"]


def test_unlinked_case_cannot_have_workflow_history(
    history_data,
):

    data = history_data

    case = db.session.get(
        models.Case,
        data["case_id"],
    )

    case.workflow_version_id = None
    case.current_stage_id = None

    db.session.commit()

    db.session.add(make_history(data))

    with pytest.raises(IntegrityError):

        db.session.commit()

    db.session.rollback()

    assert db.session.query(
        models.CaseStageHistory
    ).count() == 0
