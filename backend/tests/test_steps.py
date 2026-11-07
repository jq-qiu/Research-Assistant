"""多步骤任务应按前置证据调度，修订计划时不丢失已完成的步骤。"""

import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from app.runtime.agent import Agent
from app.runtime.policy import Policy
from app.tools.analysis import Dataset, load_table
from app.tools.data_tools import SYSTEM_PROMPT, data_registry
from tests.goals import goal
from tests.test_semantic import DRAFT, GROUPS, SPLIT, decision, request


def steps(event):
    return {row["id"]: row for row in event.data["steps"]}


class StepTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.model = AsyncMock()
        self.events = []
        self.table = load_table(Path(__file__).resolve().parents[2] / "examples" / "segments.csv")

    async def run_case(self, *responses, hybrid=True, policy=Policy()):
        self.model.chat.side_effect = responses
        agent = Agent(self.model, data_registry(self.table, semantic_review=hybrid), SYSTEM_PROMPT, policy=policy)
        return await agent.run("分析6月和7月的转化变化", on_event=self.events.append)

    def offered(self, index):
        return {tool["function"]["name"] for tool in self.model.chat.await_args_list[index].kwargs["tools"]}

    async def test_blocked_action_cannot_bypass_the_dependencies(self):
        result = await self.run_case(goal("decomposition"), SPLIT, GROUPS, SPLIT, DRAFT, decision("approve", 1, 2))
        self.assertEqual(result.status, "completed")
        initial = steps(next(e for e in self.events if e.kind == "plan.created"))
        self.assertEqual(initial["overall"]["status"], "ready")
        self.assertEqual(initial["groups"]["status"], "ready")
        self.assertEqual(initial["decomposition"]["status"], "blocked")
        self.assertEqual(initial["decomposition"]["depends_on"], ["overall", "groups"])
        self.assertNotIn("decompose_metrics", self.offered(1))
        self.assertIn("decompose_metrics", self.offered(3))
        self.assertEqual([e.data["name"] for e in self.events if e.kind == "tool.started"],
                         ["group_by_analysis", "decompose_metrics"])
        self.assertEqual([e.data["code"] for e in self.events if e.kind == "tool.failed"], ["not_allowed"])
        final = steps(next(e for e in self.events if e.kind == "plan.completed"))
        self.assertTrue(all(s["status"] == "completed" for s in final.values()))
        self.assertEqual(final["groups"]["evidence_ids"], [1])
        self.assertEqual(final["decomposition"]["evidence_ids"], [2])

    async def test_reversal_adds_a_step_and_aligned_data_does_not(self):
        result = await self.run_case(goal("attribution"), GROUPS, SPLIT, DRAFT, decision("approve", 1, 2))
        self.assertEqual(result.status, "completed")
        revision = next(e for e in self.events if e.kind == "plan.revised")
        self.assertEqual(revision.data["code"], "reversal")
        self.assertEqual(steps(revision)["decomposition"]["status"], "ready")
        self.events.clear()
        self.table = Dataset("同向", (("2026-06", "A", 100, 2), ("2026-07", "A", 100, 3)), ())
        aligned = await self.run_case(goal("attribution"), GROUPS, DRAFT, decision("approve", 1))
        self.assertEqual(aligned.calls, 1)
        self.assertNotIn("decomposition", steps(next(e for e in self.events if e.kind == "plan.completed")))

    async def test_exploration_is_revised_without_an_extra_planning_request(self):
        run = await self.run_case(goal("explore"), request("calculate_conversion_rate"), DRAFT,
                                  decision("missing_groups"), GROUPS, decision("missing_decomposition"),
                                  SPLIT, decision("approve", 1, 2))
        self.assertEqual(run.turns, 8)
        plans = [steps(e) for e in self.events if e.kind in {"plan.created", "plan.revised"}]
        self.assertEqual([list(plan) for plan in plans], [
            ["overall", "report"], ["overall", "groups", "report"],
            ["overall", "groups", "decomposition", "report"],
        ])
        self.assertEqual(plans[1]["overall"]["status"], "completed")
        self.assertEqual(plans[2]["groups"]["status"], "completed")
        self.assertNotIn("calculate_conversion_rate", self.offered(6))

    async def test_replanning_cannot_grant_new_permissions(self):
        policy = Policy(frozenset({"group_by_analysis"}))
        run = await self.run_case(goal("attribution"), GROUPS, SPLIT, DRAFT, DRAFT,
                                  hybrid=False, policy=policy)
        self.assertNotEqual(run.status, "completed")
        self.assertNotIn("decompose_metrics", self.offered(2))
        self.assertEqual([item["name"] for item in run.evidence], ["group_by_analysis"])

    async def test_rules_exploration_does_not_silently_drop_the_reversal(self):
        run = await self.run_case(goal("explore"), GROUPS, SPLIT, DRAFT, hybrid=False)
        self.assertEqual(run.status, "completed")
        self.assertIn("构成贡献 -4.80", run.answer)
