from collections import deque

class WorkflowValidationError(ValueError):

    def __init__(self, code: str):

        self.code = code

        super().__init__(code)


def _reachable_stages(
    graph: dict[int, list[int]],
    start_stage_ids: set[int],
) -> set[int]:

    visited = set(start_stage_ids)

    queue = deque(start_stage_ids)

    while queue:

        current = queue.popleft()

        for neighbor in graph[current]:

            if neighbor not in visited:

                visited.add(neighbor)

                queue.append(neighbor)

    return visited

def validate_workflow_graph(
    *,
    stage_ids: set[int],
    initial_stage_ids: set[int],
    terminal_stage_ids: set[int],
    transitions: list[tuple[int, int]],
) -> None:

    if not stage_ids:

        raise WorkflowValidationError(
            "empty_workflow"
        )

    if len(initial_stage_ids) != 1:

        raise WorkflowValidationError(
            "invalid_initial_stage_count"
        )

    if len(terminal_stage_ids) != 1:

        raise WorkflowValidationError(
            "invalid_terminal_stage_count"
        )

    if not (
        initial_stage_ids | terminal_stage_ids
    ).issubset(stage_ids):

        raise WorkflowValidationError(
            "unknown_stage"
        )

    if initial_stage_ids & terminal_stage_ids:

        raise WorkflowValidationError(
            "initial_terminal_overlap"
        )

    forward_graph = {
        stage_id: []
        for stage_id in stage_ids
    }

    reverse_graph = {
        stage_id: []
        for stage_id in stage_ids
    }

    seen_transitions = set()

    for source, target in transitions:

        if (
            source not in stage_ids
            or target not in stage_ids
        ):

            raise WorkflowValidationError(
                "unknown_stage"
            )

        if source == target:

            raise WorkflowValidationError(
                "self_transition"
            )

        if (source, target) in seen_transitions:

            raise WorkflowValidationError(
                "duplicate_transition"
            )

        if source in terminal_stage_ids:

            raise WorkflowValidationError(
                "terminal_has_outgoing_transition"
            )

        seen_transitions.add((source, target))

        forward_graph[source].append(target)

        reverse_graph[target].append(source)

    reachable = _reachable_stages(
        forward_graph,
        initial_stage_ids,
    )

    if reachable != stage_ids:

        raise WorkflowValidationError(
            "unreachable_stage"
        )

    can_reach_terminal = _reachable_stages(
        reverse_graph,
        terminal_stage_ids,
    )

    if can_reach_terminal != stage_ids:

        raise WorkflowValidationError(
            "stage_without_terminal_path"
        )
