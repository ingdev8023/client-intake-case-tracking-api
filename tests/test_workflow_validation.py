
import pytest

from app.services.workflow_validation import (
    WorkflowValidationError,
    validate_workflow_graph,
)


@pytest.mark.parametrize(
    "stages,initial,terminal,transitions",
    [
        # Linear process
        (
            {1, 2, 3},
            {1},
            {3},
            [(1, 2), (2, 3)],
        ),
        # Branching process
        (
            {1, 2, 3, 4},
            {1},
            {4},
            [(1, 2), (1, 3), (2, 4), (3, 4)],
        ),
        # Legitimate rework cycle
        (
            {1, 2, 3, 4},
            {1},
            {3},
            [(1, 2), (2, 3), (2, 4), (4, 2)],
        ),
        # Multiple terminal stages
    ],
)
def test_valid_workflow_graph(
    stages,
    initial,
    terminal,
    transitions,
):

    assert validate_workflow_graph(
        stage_ids=stages,
        initial_stage_ids=initial,
        terminal_stage_ids=terminal,
        transitions=transitions,
    ) is None


@pytest.mark.parametrize(
    "stages,initial,terminal,transitions,error_code",
    [
        (
            set(),
            set(),
            set(),
            [],
            "empty_workflow",
        ),
        (
            {1, 2},
            set(),
            {2},
            [(1, 2)],
            "invalid_initial_stage_count",
        ),
        (
            {1, 2, 3},
            {1, 2},
            {3},
            [(1, 3), (2, 3)],
            "invalid_initial_stage_count",
        ),
        (
            {1, 2},
            {1},
            set(),
            [(1, 2)],
            "invalid_terminal_stage_count",
        ),
        (
            {1, 2},
            {99},
            {2},
            [(1, 2)],
            "unknown_stage",
        ),
        (
            {1, 2},
            {1},
            {99},
            [(1, 2)],
            "unknown_stage",
        ),
        (
            {1, 2},
            {1},
            {2},
            [(1, 2), (1, 99)],
            "unknown_stage",
        ),
        (
            {1, 2},
            {1},
            {2},
            [(99, 2), (1, 2)],
            "unknown_stage",
        ),
        (
            {1, 2},
            {1},
            {2},
            [(1, 2), (2, 1)],
            "terminal_has_outgoing_transition",
        ),
        (
            {1, 2, 3},
            {1},
            {2},
            [(1, 2)],
            "unreachable_stage",
        ),
        (
            {1, 2, 3},
            {1},
            {2},
            [(1, 2), (1, 3)],
            "stage_without_terminal_path",
        ),
        (
            {1, 2, 3, 4},
            {1},
            {2},
            [(1, 2), (1, 3), (3, 4), (4, 3)],
            "stage_without_terminal_path",
        ),
                (
            {1, 2, 3},
            {1},
            {2, 3},
            [(1, 2), (1, 3)],
        "invalid_terminal_stage_count",
        ),

# Initial and terminal are the same stage
        (
            {1},
            {1},
            {1},
            [],
        "initial_terminal_overlap",
        ),

# Self-transition
        (
            {1, 2, 3},
            {1},
            {3},
            [(1, 2), (2, 2), (2, 3)],
            "self_transition",
        ),

# Duplicate directed transition
        (
            {1, 2, 3},
            {1},
            {3},
            [(1, 2), (1, 2), (2, 3)],
            "duplicate_transition",
        ),

    ],
)
def test_invalid_workflow_graph(
    stages,
    initial,
    terminal,
    transitions,
    error_code,
):

    with pytest.raises(WorkflowValidationError) as exc:

        validate_workflow_graph(
            stage_ids=stages,
            initial_stage_ids=initial,
            terminal_stage_ids=terminal,
            transitions=transitions,
        )

    assert exc.value.code == error_code
