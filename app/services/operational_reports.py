
from sqlalchemy import and_, func, select

from app.extensions.extensions import db

from app.models.models import (
    Case,
    WorkflowVersion,
    WorkflowStage,
)
import re

from datetime import datetime, date, time, timezone

from sqlalchemy import (
    and_,
    case,
    extract,
    func,
    literal,
    select,
    DateTime,
)

from sqlalchemy.orm import aliased

from app.extensions.extensions import db

from app.models.models import (
    Case,
    CaseStageHistory,
    WorkflowVersion,
    WorkflowStage,
)

from app.models.models import (
    Case,
    CaseStageHistory,
    WorkflowVersion,
    WorkflowStage,
    WorkflowTransition,
)


def get_operational_snapshot(version_id):

    if (
        type(version_id) is not int
        or not 1 <= version_id <= 2_147_483_647
    ):

        return {"error": "workflow_version_not_found"}, 404

    statement = (
        select(
            WorkflowVersion.workflow_version_id,
            WorkflowVersion.status,
            WorkflowStage.stage_id,
            WorkflowStage.stage_key,
            WorkflowStage.stage_name,
            WorkflowStage.is_terminal,
            func.count(Case.case_id).label("case_count"),
        )
        .select_from(WorkflowVersion)
        .outerjoin(
            WorkflowStage,
            WorkflowStage.workflow_version_id
            == WorkflowVersion.workflow_version_id,
        )
        .outerjoin(
            Case,
            and_(
                Case.workflow_version_id
                == WorkflowStage.workflow_version_id,

                Case.current_stage_id
                == WorkflowStage.stage_id,

                Case.is_deleted.is_(False),
            ),
        )
        .where(
            WorkflowVersion.workflow_version_id
            == version_id
        )
        .group_by(
            WorkflowVersion.workflow_version_id,
            WorkflowVersion.status,
            WorkflowStage.stage_id,
            WorkflowStage.stage_key,
            WorkflowStage.stage_name,
            WorkflowStage.is_terminal,
        )
        .order_by(WorkflowStage.stage_id)
    )

    rows = db.session.execute(statement).all()

    if not rows:

        return {"error": "workflow_version_not_found"}, 404

    if rows[0].status not in ("published", "retired"):

        return {"error": "workflow_version_not_executable"}, 409

    stages = []
    work_in_progress = 0
    terminal_cases = 0

    for row in rows:

        if row.stage_id is None:
            continue

        case_count = row.case_count

        stages.append({
            "stage_id": row.stage_id,
            "stage_key": row.stage_key,
            "stage_name": row.stage_name,
            "is_terminal": row.is_terminal,
            "case_count": case_count,
        })

        if row.is_terminal:

            terminal_cases += case_count

        else:

            work_in_progress += case_count

    return {
        "workflow_version_id": version_id,
        "total_cases": work_in_progress + terminal_cases,
        "work_in_progress": work_in_progress,
        "terminal_cases": terminal_cases,
        "stages": stages,
    }, 200

def _parse_reporting_period(start, end):

    for value in (start, end):

        if (
            not isinstance(value, str)
            or re.fullmatch(
                r"[0-9]{4}-[0-9]{2}-[0-9]{2}",
                value,
            ) is None
        ):

            return None

    try:

        start_date = date.fromisoformat(start)
        end_date = date.fromisoformat(end)

    except ValueError:

        return None

    period_days = (end_date - start_date).days

    if not 1 <= period_days <= 366:

        return None

    return (
        datetime.combine(start_date, time.min),
        datetime.combine(end_date, time.min),
    )

def _duration_seconds(start, end):

    dialect = db.session.get_bind().dialect.name

    if dialect == "postgresql":

        return extract(
            "epoch",
            end - start,
        )

    if dialect == "sqlite":

        return (
            func.julianday(end)
            - func.julianday(start)
        ) * 86400.0

    raise NotImplementedError(
        f"Unsupported reporting dialect: {dialect}"
    )

def _get_completion_metrics(
    version_id,
    period_start,
    period_end,
):

    completions = (
        select(
            CaseStageHistory.case_id,
            func.min(
                CaseStageHistory.changed_at
            ).label("completed_at"),
        )
        .select_from(CaseStageHistory)
        .join(
            Case,
            and_(
                Case.case_id
                == CaseStageHistory.case_id,

                Case.workflow_version_id
                == CaseStageHistory.workflow_version_id,
            ),
        )
        .join(
            WorkflowStage,
            and_(
                WorkflowStage.stage_id
                == CaseStageHistory.to_stage_id,

                WorkflowStage.workflow_version_id
                == CaseStageHistory.workflow_version_id,
            ),
        )
        .where(
            CaseStageHistory.workflow_version_id
            == version_id,

            Case.is_deleted.is_(False),

            WorkflowStage.is_terminal.is_(True),

            CaseStageHistory.from_stage_id.is_not(None),

            CaseStageHistory.changed_at >= period_start,
            CaseStageHistory.changed_at < period_end,
        )
        .group_by(CaseStageHistory.case_id)
        .cte("completions")
    )

    initialization = aliased(CaseStageHistory)

    duration = case(
        (
            and_(
                initialization.changed_at.is_not(None),

                initialization.changed_at
                <= completions.c.completed_at,
            ),
            _duration_seconds(
                initialization.changed_at,
                completions.c.completed_at,
            ),
        ),
        else_=None,
    )

    statement = (
        select(
            func.count(
                completions.c.case_id
            ).label("throughput"),

            func.count(
                duration
            ).label("measured_cases"),

            func.avg(
                duration
            ).label("average_seconds"),
        )
        .select_from(completions)
        .outerjoin(
            initialization,
            and_(
                initialization.case_id
                == completions.c.case_id,

                initialization.workflow_version_id
                == version_id,

                initialization.from_stage_id.is_(None),
            ),
        )
    )

    row = db.session.execute(statement).one()

    return {
        "throughput": row.throughput,
        "turnaround_time": {
            "average_seconds": (
                float(row.average_seconds)
                if row.average_seconds is not None
                else None
            ),
            "measured_cases": row.measured_cases,
            "unknown_cases": (
                row.throughput - row.measured_cases
            ),
        },
    }

def _get_stage_aging(version_id, as_of):

    ranked_history = (
        select(
            CaseStageHistory.case_id,
            CaseStageHistory.to_stage_id,
            CaseStageHistory.changed_at,

            func.row_number().over(
                partition_by=CaseStageHistory.case_id,
                order_by=CaseStageHistory.history_id.desc(),
            ).label("row_number"),
        )
        .where(
            CaseStageHistory.workflow_version_id
            == version_id
        )
        .cte("ranked_history")
    )

    duration = case(
        (
            and_(
                ranked_history.c.to_stage_id
                == WorkflowStage.stage_id,

                ranked_history.c.changed_at <= as_of,
            ),
            _duration_seconds(
                ranked_history.c.changed_at,
                literal(as_of, type_=DateTime()),
            ),
        ),
        else_=None,
    )

    statement = (
        select(
            WorkflowStage.stage_id,
            WorkflowStage.stage_key,
            WorkflowStage.stage_name,

            func.count(
                Case.case_id
            ).label("case_count"),

            func.count(
                duration
            ).label("known_count"),

            func.avg(
                duration
            ).label("average_seconds"),
        )
        .select_from(WorkflowStage)
        .outerjoin(
            Case,
            and_(
                Case.workflow_version_id
                == WorkflowStage.workflow_version_id,

                Case.current_stage_id
                == WorkflowStage.stage_id,

                Case.is_deleted.is_(False),
            ),
        )
        .outerjoin(
            ranked_history,
            and_(
                ranked_history.c.case_id
                == Case.case_id,

                ranked_history.c.row_number == 1,
            ),
        )
        .where(
            WorkflowStage.workflow_version_id
            == version_id,

            WorkflowStage.is_terminal.is_(False),
        )
        .group_by(
            WorkflowStage.stage_id,
            WorkflowStage.stage_key,
            WorkflowStage.stage_name,
        )
        .order_by(WorkflowStage.stage_id)
    )

    rows = db.session.execute(statement).all()

    return [
        {
            "stage_id": row.stage_id,
            "stage_key": row.stage_key,
            "stage_name": row.stage_name,
            "case_count": row.case_count,
            "known_count": row.known_count,
            "unknown_count": (
                row.case_count - row.known_count
            ),
            "average_seconds": (
                float(row.average_seconds)
                if row.average_seconds is not None
                else None
            ),
        }
        for row in rows
    ]


def get_operational_performance(
    version_id,
    start,
    end,
):

    period = _parse_reporting_period(start, end)

    if period is None:

        return {"error": "invalid_reporting_period"}, 400

    if (
        type(version_id) is not int
        or not 1 <= version_id <= 2_147_483_647
    ):

        return {
            "error": "workflow_version_not_found"
        }, 404

    version = db.session.get(
        WorkflowVersion,
        version_id,
    )

    if version is None:

        return {
            "error": "workflow_version_not_found"
        }, 404

    if version.status not in ("published", "retired"):

        return {
            "error": "workflow_version_not_executable"
        }, 409

    period_start, period_end = period

    as_of = datetime.now(
        timezone.utc
    ).replace(tzinfo=None)

    completion_metrics = _get_completion_metrics(
        version_id,
        period_start,
        period_end,
    )

    stage_aging = _get_stage_aging(
        version_id,
        as_of,
    )

    return {
        "workflow_version_id": version_id,
        "period": {
            "start": start,
            "end": end,
        },
        "as_of": as_of.isoformat() + "Z",
        **completion_metrics,
        "stage_aging": stage_aging,
    }, 200

def _parse_transition_ids(values):

    if not isinstance(values, list) or not values:
        return None

    transition_ids = set()

    for value in values:

        if (
            not isinstance(value, str)
            or re.fullmatch(r"[0-9]{1,10}", value) is None
        ):

            return None

        transition_id = int(value)

        if not 1 <= transition_id <= 2_147_483_647:
            return None

        transition_ids.add(transition_id)

    return sorted(transition_ids)

def get_rework_report(
    version_id,
    start,
    end,
    transition_ids,
):

    period = _parse_reporting_period(start, end)

    if period is None:

        return {
            "error": "invalid_reporting_period"
        }, 400

    if (
        type(version_id) is not int
        or not 1 <= version_id <= 2_147_483_647
    ):

        return {
            "error": "workflow_version_not_found"
        }, 404

    version = db.session.get(
        WorkflowVersion,
        version_id,
    )

    if version is None:

        return {
            "error": "workflow_version_not_found"
        }, 404

    if version.status not in ("published", "retired"):

        return {
            "error": "workflow_version_not_executable"
        }, 409

    selected_ids = _parse_transition_ids(
        transition_ids
    )

    if selected_ids is None:

        return {
            "error": "invalid_rework_transitions"
        }, 400

    valid_ids = set(
        db.session.scalars(
            select(WorkflowTransition.transition_id)
            .where(
                WorkflowTransition.workflow_version_id
                == version_id,

                WorkflowTransition.transition_id.in_(
                    selected_ids
                ),
            )
        ).all()
    )

    if valid_ids != set(selected_ids):

        return {
            "error": "invalid_rework_transitions"
        }, 400

    period_start, period_end = period

    statement = (
        select(
            func.count(
                CaseStageHistory.history_id
            ).label("total_movements"),

            func.count(
                WorkflowTransition.transition_id
            ).label("rework_movements"),
        )
        .select_from(CaseStageHistory)
        .join(
            Case,
            and_(
                Case.case_id
                == CaseStageHistory.case_id,

                Case.workflow_version_id
                == CaseStageHistory.workflow_version_id,
            ),
        )
        .outerjoin(
            WorkflowTransition,
            and_(
                WorkflowTransition.workflow_version_id
                == CaseStageHistory.workflow_version_id,

                WorkflowTransition.from_stage_id
                == CaseStageHistory.from_stage_id,

                WorkflowTransition.to_stage_id
                == CaseStageHistory.to_stage_id,

                WorkflowTransition.transition_id.in_(
                    selected_ids
                ),
            ),
        )
        .where(
            CaseStageHistory.workflow_version_id
            == version_id,

            Case.is_deleted.is_(False),

            CaseStageHistory.from_stage_id.is_not(None),

            CaseStageHistory.changed_at >= period_start,
            CaseStageHistory.changed_at < period_end,
        )
    )

    row = db.session.execute(statement).one()

    total = row.total_movements
    rework = row.rework_movements

    return {
        "workflow_version_id": version_id,
        "period": {
            "start": start,
            "end": end,
        },
        "selected_transition_ids": selected_ids,
        "total_movements": total,
        "rework_movements": rework,
        "rework_rate_percent": (
            rework / total * 100
            if total > 0
            else None
        ),
    }, 200

