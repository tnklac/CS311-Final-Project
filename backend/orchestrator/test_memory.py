from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from langchain_core.messages.utils import count_tokens_approximately
from langchain_core.runnables import RunnableLambda
from langgraph.types import Command

from backend.memory.context import PLANNER_TOKEN_BUDGET
from backend.orchestrator import Plan, ResultCondition, ResultReference, Task, open_orchestrator


class MemoryTests(IsolatedAsyncioTestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.database = Path(directory) / "data" / "assistant.sqlite3"
        self.calls = []
        self.planner_inputs = []

    def graph_with(self, *plans, agent_data=None):
        decisions = iter(plans)

        async def planner(messages):
            self.planner_inputs.append(messages)
            return next(decisions)

        async def agent(task, previous_results):
            self.calls.append(task.instruction)
            return {"ok": True, "message": "Task completed.", "data": agent_data or {}}

        return open_orchestrator(
            planner=RunnableLambda(planner),
            home=agent,
            google=agent,
            uber=agent,
            database_path=self.database,
        )

    async def test_history_and_confirmation_survive_reopening(self):
        config = {"configurable": {"thread_id": "lights"}}
        request = "Turn off the lights."
        plan = Plan(kind="tasks", tasks=[Task(domain="home", instruction=request, access="write")])
        async with self.graph_with(plan) as graph:
            state = await graph.ainvoke({"messages": [("user", request)]}, config)
            self.assertEqual(state["__interrupt__"][0].value["kind"], "confirmation")
        self.assertEqual(self.calls, [])

        async with self.graph_with() as graph:
            saved = await graph.aget_state(config)
            self.assertEqual(saved.values["messages"][0].content, request)
            state = await graph.ainvoke(Command(resume=True), config)
            self.assertEqual(state["messages"][-1].content, "Task completed.")
        self.assertEqual(self.calls, [request])

        async with self.graph_with() as graph:
            saved = await graph.aget_state(config)
            self.assertEqual(saved.values["messages"][-1].content, "Task completed.")
            other_config = {"configurable": {"thread_id": "other"}}
            other = await graph.aget_state(other_config)
            self.assertEqual(other.values, {})

    async def test_long_history_keeps_active_request_across_clarifications(self):
        config = {"configurable": {"thread_id": "rides"}}
        old_request = "Show the archived timetable."
        old_reply = "Archived calendar entry. " * PLANNER_TOKEN_BUDGET
        recent_request = "Is it possible to look up rides?"
        recent_reply = "Yes, I can check ride options."
        request = "Look up a ride for me."
        destination_question = "Where are you going?"
        pickup_question = "Where should the ride pick you up?"
        task = Task(
            domain="uber",
            instruction="Find rides from Main Street to the airport.",
            access="read",
        )

        async with self.graph_with(
            Plan(kind="reply", message=old_reply),
            Plan(kind="reply", message=recent_reply),
            Plan(kind="clarification", message=destination_question),
        ) as graph:
            for content in (old_request, recent_request, request):
                await graph.ainvoke({"messages": [("user", content)]}, config)

        async with self.graph_with(
            Plan(kind="clarification", message=pickup_question),
            Plan(kind="tasks", tasks=[task]),
        ) as graph:
            state = await graph.ainvoke(Command(resume="The airport"), config)
            self.assertEqual(state["__interrupt__"][0].value["message"], pickup_question)
            state = await graph.ainvoke(Command(resume="Main Street"), config)
            saved = await graph.aget_state(config)

        prompt = self.planner_inputs[-1]
        self.assertLessEqual(count_tokens_approximately(prompt), PLANNER_TOKEN_BUDGET)
        self.assertEqual(
            [message.content for message in prompt[1:]],
            [
                recent_request, recent_reply, request, destination_question, "The airport",
                pickup_question, "Main Street",
            ],
        )
        self.assertEqual([message.content for message in saved.values["messages"][:2]], [
            old_request, old_reply,
        ])
        self.assertEqual(state["messages"][-1].content, "Task completed.")
        self.assertEqual(self.calls, [task.instruction])

    async def test_confirmed_conditional_write_can_be_skipped_after_reopening(self):
        check = Task(id="check", domain="home", instruction="Check the light", access="read")
        turn_off = Task(
            domain="home",
            instruction="Turn off the light",
            access="write",
            condition=ResultCondition(
                source=ResultReference(task_id="check", field="on"), equals=True
            ),
        )
        config = {"configurable": {"thread_id": "conditional-write"}}
        request = {"messages": [("user", "If the light is on, turn it off.")]}

        async with self.graph_with(Plan(kind="tasks", tasks=[check, turn_off])) as graph:
            state = await graph.ainvoke(request, config)
            self.assertEqual(state["__interrupt__"][0].value["kind"], "confirmation")
            self.assertEqual(self.calls, [])

        async with self.graph_with(agent_data={"on": False}) as graph:
            state = await graph.ainvoke(Command(resume=True), config)
            self.assertEqual(
                state["results"], [{"ok": True, "message": "Task completed.", "data": {"on": False}}]
            )
        self.assertEqual(self.calls, ["Check the light"])
