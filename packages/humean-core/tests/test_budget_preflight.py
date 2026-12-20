"""Offline regression tests for budget preflight and routing metadata."""

import unittest
from unittest.mock import Mock

from humean_core import Capability, Task
from humean_core.router import NoEligibleCapabilityError, select_capability
from humean_core.run_task import BudgetEnforcementError, run


def cap(id_, *, status="active", domain="general", **metadata):
    return Capability(
        id=id_, kind="model", status=status, domain=domain, metadata=metadata
    )


class BudgetPreflightTests(unittest.TestCase):
    def test_budget_filters_unknown_expensive_and_inactive_capabilities(self):
        pool = [
            cap("unknown", cost_input_usd=0, cost_output_usd=0),
            cap("expensive", max_task_cost_usd=2),
            cap("candidate", status="candidate", max_task_cost_usd=0),
            cap("wrong-domain", domain="finance", max_task_cost_usd=0),
            cap("affordable", max_task_cost_usd=0.5),
        ]
        route = select_capability(
            Task(prompt="test", domain="general", budget_usd=0.5), pool
        )
        self.assertEqual(route.capability_ids, ("affordable",))
        self.assertIn("max_task_cost_usd=0.5", route.rationale)

    def test_zero_budget_accepts_only_explicitly_zero_ceiling(self):
        pool = [cap("unknown"), cap("paid", max_task_cost_usd=0.01)]
        task = Task(prompt="test", budget_usd=0)
        with self.assertRaises(NoEligibleCapabilityError):
            select_capability(task, pool)
        pool.append(cap("free", max_task_cost_usd=0))
        self.assertEqual(select_capability(task, pool).capability_ids, ("free",))

    def test_invalid_budget_rejected_before_provider_execution(self):
        executor = Mock()
        adapter = Mock()
        for value in (float("nan"), float("inf"), -0.01, True, "1"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                run(
                    Task(prompt="test", budget_usd=value),
                    [cap("free", max_task_cost_usd=0)],
                    executor=executor,
                    budgeted_executor=adapter,
                )
        executor.assert_not_called()
        adapter.assert_not_called()

    def test_invalid_cost_ceiling_rejected(self):
        for value in (float("nan"), float("inf"), -1, True, "0", None):
            with self.subTest(value=value), self.assertRaises(NoEligibleCapabilityError):
                select_capability(
                    Task(prompt="test", budget_usd=1),
                    [cap("invalid", max_task_cost_usd=value)],
                )

    def test_no_eligible_route_never_executes(self):
        executor = Mock()
        adapter = Mock()
        with self.assertRaises(NoEligibleCapabilityError):
            run(
                Task(prompt="test", budget_usd=1),
                [cap("expensive", max_task_cost_usd=2)],
                executor=executor,
                budgeted_executor=adapter,
            )
        executor.assert_not_called()
        adapter.assert_not_called()

    def test_legacy_executor_is_never_used_for_budgeted_task(self):
        executor = Mock()
        with self.assertRaises(BudgetEnforcementError):
            run(
                Task(prompt="test", budget_usd=1),
                [cap("declared-free", max_task_cost_usd=0)],
                executor=executor,
            )
        executor.assert_not_called()

    def test_explicit_budget_enforcer_receives_selected_ceiling(self):
        executor = Mock()
        adapter = Mock(return_value="local offline result")
        decision = run(
            Task(prompt="test", budget_usd=1),
            [cap("local", max_task_cost_usd=0.25, reliability=0.8)],
            executor=executor,
            budgeted_executor=adapter,
        )
        executor.assert_not_called()
        adapter.assert_called_once_with("local", "test", 0.25)
        self.assertEqual(decision.result_summary, "local offline result")

    def test_budgeted_failure_does_not_retry_or_fall_back(self):
        executor = Mock()
        adapter = Mock(side_effect=RuntimeError("test failure"))
        decision = run(
            Task(prompt="test", budget_usd=1),
            [cap("local", max_task_cost_usd=0.25, reliability=0.8)],
            executor=executor,
            budgeted_executor=adapter,
        )
        executor.assert_not_called()
        adapter.assert_called_once()
        self.assertEqual(decision.uncertainty, 1)
        self.assertEqual(decision.evidence[0].confidence, 0)
        self.assertTrue(decision.requires_human_approval)

    def test_partial_or_malformed_unit_prices_are_not_free(self):
        pool = [
            cap("partial", cost_input_usd=0),
            cap("null", cost_input_usd=None, cost_output_usd=0),
            cap("nan", cost_input_usd=float("nan"), cost_output_usd=0),
            cap("negative", cost_input_usd=-1, cost_output_usd=0),
            cap("valid", cost_input_usd=1, cost_output_usd=0),
        ]
        self.assertEqual(select_capability(Task(prompt="test"), pool).capability_ids, ("valid",))

    def test_duplicate_ids_cannot_bypass_filtering(self):
        pool = [cap("same", status="candidate"), cap("same", max_task_cost_usd=0)]
        executor = Mock()
        with self.assertRaises(ValueError):
            run(Task(prompt="test"), pool, executor=executor)
        executor.assert_not_called()

    def test_stable_tie_break(self):
        first = cap("a", cost_input_usd=1, cost_output_usd=0, reliability=0.9)
        second = cap("b", cost_input_usd=1, cost_output_usd=0, reliability=0.9)
        for pool in ([first, second], [second, first]):
            self.assertEqual(select_capability(Task(prompt="test"), pool).capability_ids, ("a",))

    def test_invalid_and_zero_reliability_do_not_become_half_confidence(self):
        for reliability in (0, None, -1, 2, float("nan"), "0.9"):
            with self.subTest(reliability=reliability):
                decision = run(
                    Task(prompt="test"),
                    [cap("a", reliability=reliability)],
                    executor=Mock(return_value="ok"),
                )
                self.assertEqual(decision.uncertainty, 1)
                self.assertEqual(decision.evidence[0].confidence, 0)
