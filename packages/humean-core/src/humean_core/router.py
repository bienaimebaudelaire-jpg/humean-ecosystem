"""Minimal routing logic for RouteCore.

Only active, domain-compatible capabilities can be selected. A budgeted
task additionally requires a declared per-task cost ceiling.
"""

from __future__ import annotations

import math

from humean_core import Capability, Route, Task


class NoEligibleCapabilityError(RuntimeError):
    """Raised when no capability in the pool can serve the task."""


def _nonnegative_number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) and number >= 0 else None


def _cost_estimate(capability: Capability) -> float | None:
    # Input/output unit prices are only a ranking heuristic. Both must be
    # declared and valid; unknown/partial pricing is not free execution.
    meta = capability.metadata
    input_cost = _nonnegative_number(meta.get("cost_input_usd"))
    output_cost = _nonnegative_number(meta.get("cost_output_usd"))
    if input_cost is None or output_cost is None:
        return None
    return _nonnegative_number(input_cost + output_cost)


def max_task_cost_usd(capability: Capability) -> float | None:
    """Return a reviewed total per-task ceiling, never a unit-price sum."""
    return _nonnegative_number(capability.metadata.get("max_task_cost_usd"))


def declared_reliability(capability: Capability) -> float | None:
    score = _nonnegative_number(capability.metadata.get("reliability"))
    return score if score is not None and score <= 1 else None


def _sort_key(
    capability: Capability, *, budgeted: bool
) -> tuple[bool, float, bool, float, str]:
    cost = max_task_cost_usd(capability) if budgeted else _cost_estimate(capability)
    reliability = declared_reliability(capability)
    # Unknown costs rank last. For an equal cost, prefer known reliability
    # and then a stable ID tie-break, independent of input order.
    return (
        cost is None,
        cost or 0.0,
        reliability is None,
        -(reliability or 0.0),
        capability.id,
    )


def select_capability(task: Task, pool: list[Capability], task_id: str = "unscored") -> Route:
    budget = _nonnegative_number(task.budget_usd)
    if task.budget_usd is not None and budget is None:
        raise ValueError("budget_usd must be a finite nonnegative number or None.")

    # run() resolves the selected capability by ID. Duplicate IDs would
    # make that resolution ambiguous and could bypass a status/budget gate.
    if len({c.id for c in pool}) != len(pool):
        raise ValueError("Capability IDs must be unique.")

    eligible = [
        c
        for c in pool
        if c.status == "active" and (task.domain is None or c.domain in (None, task.domain))
    ]

    if not eligible:
        raise NoEligibleCapabilityError(
            f"No active capability matches domain={task.domain!r}. "
            "Candidates require human review first."
        )

    if budget is not None:
        eligible = [
            c
            for c in eligible
            if (ceiling := max_task_cost_usd(c)) is not None and ceiling <= budget
        ]
        if not eligible:
            raise NoEligibleCapabilityError(
                "No active domain-compatible capability has a declared per-task "
                f"cost ceiling within budget_usd={budget!r}."
            )

    eligible.sort(key=lambda c: _sort_key(c, budgeted=budget is not None))
    chosen = eligible[0]
    reliability = declared_reliability(chosen)
    reliability_str = str(reliability) if reliability is not None else "unknown"

    if budget is not None:
        cost_description = (
            f"max_task_cost_usd={max_task_cost_usd(chosen)!r}, budget_usd={budget!r}"
        )
    else:
        cost = _cost_estimate(chosen)
        cost_str = f"{cost:.4f}" if cost is not None else "unknown (ranked last)"
        cost_description = f"cost_estimate={cost_str} (unit-price ranking heuristic)"

    rationale = (
        f"Selected '{chosen.id}' (domain={chosen.domain!r}): cheapest eligible "
        f"active capability, {cost_description}, reliability={reliability_str}."
    )

    return Route(task_id=task_id, capability_ids=(chosen.id,), rationale=rationale)
