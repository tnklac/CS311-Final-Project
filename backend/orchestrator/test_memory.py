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

    async def test_completed_write_history_survives_reopening(self):
        config = {"configurable": {"thread_id": "lights"}}
        request = "Turn off the lights."
        plan = Plan(kind="tasks", tasks=[Task(domain="home", instruction=request, access="write")])
        async with self.graph_with(plan) as graph:
            state = await graph.ainvoke({"messages": [("user", request)]}, config)
            self.assertNotIn("__interrupt__", state)
        self.assertEqual(self.calls, [request])

        async with self.graph_with() as graph:
            saved = await graph.aget_state(config)
            self.assertEqual(
                [message.content for message in saved.values["messages"]],
                [request, "Task completed."],
            )
            other_config = {"configurable": {"thread_id": "other"}}
            other = await graph.aget_state(other_config)
            self.assertEqual(other.values, {})

    async def test_saved_place_is_available_in_another_thread_after_reopening(self):
        original = {"configurable": {"thread_id": "save-place"}}
        other = {"configurable": {"thread_id": "use-place"}}
        save = "Remember that my Office is at 12 Main Street."
        async with self.graph_with() as graph:
            state = await graph.ainvoke({"messages": [("user", save)]}, original)
            self.assertEqual(state["messages"][-1].content, "Saved office at 12 Main Street.")

        ride = Task(domain="uber", access="read", instruction="Find rides to 12 Main Street.")
        async with self.graph_with(
            Plan(kind="tasks", tasks=[ride]), Plan(kind="reply", message="Here is your calendar.")
        ) as graph:
            await graph.ainvoke({"messages": [("user", "Find rides to my OFFICE.")]}, other)
            await graph.ainvoke({"messages": [("user", "Show my calendar.")]}, other)

        self.assertIn(
            'Saved facts (JSON): {"place": {"office": "12 Main Street"}}',
            self.planner_inputs[0][0].content,
        )
        self.assertNotIn("Saved facts (JSON):", self.planner_inputs[1][0].content)
        self.assertEqual(self.calls, [ride.instruction])

    async def test_place_updates_and_forgetting_do_not_reuse_the_old_address(self):
        config = {"configurable": {"thread_id": "update-place"}}
        ride = Task(domain="uber", access="read", instruction="Find rides to 50 Pine Street.")
        reply = Plan(kind="reply", message="Your office is at 34 Oak Street.")
        clarification = Plan(kind="clarification", message="What is your office address?")
        async with self.graph_with(Plan(kind="tasks", tasks=[ride]), reply, clarification) as graph:
            async def send(text):
                return await graph.ainvoke({"messages": [("user", text)]}, config)

            await send("Remember that my office is at 12 Main Street")
            await send("Update my Office address to 34 Oak Street.")
            await send("Find rides to my office. Use 50 Pine Street for this trip.")
            await send("What is my office address?")
            removed = await send("Forget my office address.")
            self.assertEqual(removed["messages"][-1].content, "Removed the saved address for office.")
            state = await send("Find rides to my office.")

        ride_context, lookup_context, forgotten_context = self.planner_inputs
        for context in (ride_context, lookup_context):
            self.assertIn('Saved facts (JSON): {"place": {"office": "34 Oak Street"}}',
                          context[0].content)
        self.assertIn("50 Pine Street", ride_context[-1].content)
        self.assertNotIn("Saved facts (JSON):", forgotten_context[0].content)
        self.assertEqual(state["__interrupt__"][0].value["message"], clarification.message)
        self.assertEqual(self.calls, [ride.instruction])

    async def test_device_alias_and_contact_persist_and_change_independently(self):
        original = {"configurable": {"thread_id": "save-facts"}}
        other = {"configurable": {"thread_id": "use-facts"}}
        async with self.graph_with() as graph:
            for command, expected in (
                ("Remember device alias Studio as light.studio.",
                 "Saved device alias studio as light.studio."),
                ("Remember contact Studio as studio@example.com.",
                 "Saved contact studio as studio@example.com."),
            ):
                state = await graph.ainvoke({"messages": [("user", command)]}, original)
                self.assertEqual(state["messages"][-1].content, expected)

        home = Task(domain="home", access="read", instruction="Check light.studio.")
        google = Task(domain="google", access="write", instruction="Invite new@example.com.")
        async with self.graph_with(
            Plan(kind="tasks", tasks=[home]), Plan(kind="tasks", tasks=[google])
        ) as graph:
            for command in (
                "Check whether Studio is on.",
                "Update contact Studio to new@example.com.",
                "Update device alias Studio to light.new_studio.",
                "Forget device alias Studio.",
                "Invite Studio to my next meeting.",
                "Forget contact Studio.",
            ):
                await graph.ainvoke({"messages": [("user", command)]}, other)

            saved = await graph.aget_state(other)
            self.assertEqual(saved.values["messages"][-1].content,
                             "Removed the saved contact for studio.")

        initial, updated = [messages[0].content for messages in self.planner_inputs]
        self.assertIn('"contact": {"studio": "studio@example.com"}', initial)
        self.assertIn('"device_alias": {"studio": "light.studio"}', initial)
        self.assertIn('Saved facts (JSON): {"contact": {"studio": "new@example.com"}}', updated)
        self.assertEqual(self.calls, [home.instruction, google.instruction])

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

    async def test_conditional_write_after_reopening_and_clarification(self):
        check = Task(id="check", domain="home", instruction="Check the light", access="read")
        turn_off = Task(
            domain="home",
            instruction="Turn off the light",
            access="write",
            condition=ResultCondition(
                source=ResultReference(task_id="check", field="on"), equals=True
            ),
        )
        request = {"messages": [("user", "If a light is on, turn it off.")]}
        plan = Plan(kind="tasks", tasks=[check, turn_off])
        for is_on in (False, True):
            with self.subTest(is_on=is_on):
                self.calls.clear()
                config = {"configurable": {"thread_id": f"conditional-write-{is_on}"}}
                question = Plan(kind="clarification", message="Which light?")
                async with self.graph_with(question) as graph:
                    state = await graph.ainvoke(request, config)
                    self.assertEqual(state["__interrupt__"][0].value["kind"], "clarification")
                self.assertEqual(self.calls, [])

                async with self.graph_with(plan, agent_data={"on": is_on}) as graph:
                    state = await graph.ainvoke(Command(resume="The living room light"), config)
                    self.assertNotIn("__interrupt__", state)
                expected = [check.instruction, turn_off.instruction] if is_on else [check.instruction]
                self.assertEqual(self.calls, expected)
