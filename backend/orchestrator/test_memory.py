from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from langchain_core.runnables import RunnableLambda
from langgraph.types import Command

from backend.orchestrator import Plan, Task, open_orchestrator


class MemoryTests(IsolatedAsyncioTestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.database = Path(directory) / "data" / "assistant.sqlite3"
        self.calls = []

    def graph_with(self, *plans):
        decisions = iter(plans)

        async def planner(messages):
            return next(decisions)

        async def agent(task, previous_results):
            self.calls.append(task.instruction)
            return {"ok": True, "message": "Task completed."}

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
