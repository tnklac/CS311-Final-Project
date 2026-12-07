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

    async def test_new_conversation_uses_updated_place_after_reopening(self):
        save_config = {"configurable": {"thread_id": "save-place"}}
        async with self.graph_with(
            Plan(kind="save_place", place_name="Office", address="12 Main Street"),
            Plan(kind="save_place", place_name="office", address="25 Oak Street"),
        ) as graph:
            state = await graph.ainvoke(
                {"messages": [("user", "Remember my office address is 12 Main Street.")]}, save_config
            )
            self.assertEqual(state["messages"][-1].content, "Saved Office as 12 Main Street.")
            await graph.ainvoke(
                {"messages": [("user", "Update my office address to 25 Oak Street.")]}, save_config
            )

        ride = Task(domain="uber", instruction="Book a ride to {{place:office}}.", access="write")
        new_config = {"configurable": {"thread_id": "new-chat"}}
        async with self.graph_with(
            Plan(kind="get_place", place_name="OFFICE"),
            Plan(kind="tasks", tasks=[ride]),
        ) as graph:
            state = await graph.ainvoke(
                {"messages": [("user", "Where is my saved office?")]}, new_config
            )
            self.assertEqual(
                state["messages"][-1].content, "The saved address for OFFICE is 25 Oak Street."
            )
            state = await graph.ainvoke(
                {"messages": [("user", "Book a ride to my office.")]}, new_config
            )
            self.assertIn(
                "Book a ride to 25 Oak Street.", state["__interrupt__"][0].value["message"]
            )
            self.assertEqual(self.calls, [])
            await graph.ainvoke(Command(resume=True), new_config)
        self.assertEqual(self.calls, ["Book a ride to 25 Oak Street."])

    async def test_missing_place_prompts_without_saving_the_one_time_address(self):
        named_ride = Task(
            domain="uber", instruction="Look up rides to {{place:office}}.", access="read"
        )
        one_time_ride = Task(
            domain="uber", instruction="Look up rides to 12 Main Street.", access="read"
        )
        config = {"configurable": {"thread_id": "ride"}}
        async with self.graph_with(
            Plan(kind="tasks", tasks=[named_ride]),
            Plan(kind="tasks", tasks=[one_time_ride]),
            Plan(kind="get_place", place_name="office"),
        ) as graph:
            state = await graph.ainvoke(
                {"messages": [("user", "Look up rides to my office.")]}, config
            )
            self.assertEqual(
                state["__interrupt__"][0].value,
                {"kind": "clarification", "message": "What address should I use for office?"},
            )
            self.assertEqual(self.calls, [])
            await graph.ainvoke(Command(resume="12 Main Street"), config)
            state = await graph.ainvoke(
                {"messages": [("user", "Where is my saved office?")]}, config
            )
            self.assertEqual(state["messages"][-1].content, "No address is saved for office.")
        self.assertEqual(self.calls, ["Look up rides to 12 Main Street."])
