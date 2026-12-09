from unittest import IsolatedAsyncioTestCase

from langchain_core.runnables import RunnableLambda
from langgraph.types import Command
from pydantic import ValidationError

from backend.orchestrator import (
    InputBinding,
    Plan,
    ResultCondition,
    ResultReference,
    Task,
    build_orchestrator,
)


class WorkflowTests(IsolatedAsyncioTestCase):
    config = {"configurable": {"thread_id": "test"}}

    def graph_with(self, *plans, failing_domain=None, calendar_data=None):
        self.calls = []
        self.planner_inputs = []
        self.task_inputs = []
        decisions = iter(plans)

        async def planner(messages):
            self.planner_inputs.append([message.content for message in messages])
            return next(decisions)

        def agent(domain):
            async def run(task, previous_results):
                self.assertEqual(task.domain, domain)
                self.calls.append((domain, len(previous_results)))
                self.task_inputs.append(task.inputs)
                result = {"ok": domain != failing_domain, "message": f"Result from {domain}"}
                if domain == "google" and calendar_data is not None:
                    result["data"] = calendar_data
                return result

            return run

        return build_orchestrator(
            planner=RunnableLambda(planner),
            home=agent("home"),
            google=agent("google"),
            uber=agent("uber"),
        )

    def three_step_plan(self, access="read"):
        return Plan(
            kind="tasks",
            tasks=[
                Task(domain="google", instruction="Check the calendar", access="read"),
                Task(domain="home", instruction="Check the lights", access="read"),
                Task(domain="uber", instruction="Handle the ride", access=access),
            ],
        )

    async def test_read_plan_runs_in_requested_order(self):
        graph = self.graph_with(self.three_step_plan())
        state = await graph.ainvoke(
            {"messages": [("user", "Check my calendar, check the lights, then look up my ride")]},
            self.config,
        )
        self.assertEqual(self.calls, [("google", 0), ("home", 1), ("uber", 2)])
        self.assertEqual(len(state["results"]), 3)
        self.assertEqual(
            state["messages"][-1].content,
            "Result from google\nResult from home\nResult from uber",
        )
        self.assertNotIn("__interrupt__", state)

    async def test_clarification_then_confirmation(self):
        graph = self.graph_with(
            Plan(kind="clarification", message="Where would you like to go?"),
            self.three_step_plan(access="write"),
        )
        request = "Check my calendar, check the lights, then book a ride"
        state = await graph.ainvoke({"messages": [("user", request)]}, self.config)
        clarification = state["__interrupt__"][0].value
        self.assertEqual(clarification["kind"], "clarification")
        self.assertEqual(clarification["message"], "Where would you like to go?")
        state = await graph.ainvoke(Command(resume="The airport"), self.config)
        self.assertEqual(
            self.planner_inputs[-1][1:], [request, clarification["message"], "The airport"]
        )
        confirmation = state["__interrupt__"][0].value
        self.assertEqual(confirmation["kind"], "confirmation")
        self.assertEqual(
            confirmation["message"],
            "Do you want to proceed with these steps?\n"
            "- Check the calendar\n- Check the lights\n- Handle the ride",
        )
        state = await graph.ainvoke(Command(resume="yes"), self.config)
        self.assertEqual(state["__interrupt__"][0].value["kind"], "confirmation")
        self.assertEqual(self.calls, [])
        await graph.ainvoke(Command(resume=True), self.config)
        self.assertEqual(self.calls, [("google", 0), ("home", 1), ("uber", 2)])

    async def test_rejection_and_thread_history(self):
        graph = self.graph_with(
            self.three_step_plan(access="write"),
            Plan(kind="reply", message="The previous request was canceled."),
            Plan(kind="reply", message="Hello."),
        )
        request = {"messages": [("user", "Book a ride")]}
        await graph.ainvoke(request, self.config)
        state = await graph.ainvoke(Command(resume=False), self.config)
        self.assertEqual(state["messages"][-1].content, "The request was canceled.")
        self.assertEqual(self.calls, [])

        followup = {"messages": [("user", "What happened to my previous request?")]}
        state = await graph.ainvoke(followup, self.config)
        self.assertEqual(state["messages"][-1].content, "The previous request was canceled.")
        self.assertIn("Book a ride", self.planner_inputs[-1][1:])
        other_thread = {"configurable": {"thread_id": "other"}}
        await graph.ainvoke({"messages": [("user", "Hello")]}, other_thread)
        self.assertEqual(self.planner_inputs[-1][1:], ["Hello"])

    async def test_failure_stops_later_tasks(self):
        graph = self.graph_with(self.three_step_plan(), failing_domain="home")
        state = await graph.ainvoke(
            {"messages": [("user", "Check my calendar, check the lights, then look up my ride")]},
            self.config,
        )
        self.assertEqual(self.calls, [("google", 0), ("home", 1)])
        self.assertIn("The remaining steps were skipped.", state["messages"][-1].content)

    def meeting_tasks(self):
        return [
            Task(id="meeting", domain="google", instruction="Find the next meeting", access="read"),
            Task(
                id="ride",
                domain="uber",
                instruction="Look up rides to the meeting",
                access="read",
                inputs_from=[
                    InputBinding(name="destination", source=ResultReference(task_id="meeting", field="address"))
                ],
            ),
        ]

    async def test_resolves_inputs_from_an_earlier_result(self):
        plan = Plan(kind="tasks", tasks=self.meeting_tasks())
        graph = self.graph_with(plan, calendar_data={"address": "12 Main Street"})
        await graph.ainvoke({"messages": [("user", "Find rides to my next meeting.")]}, self.config)
        self.assertEqual(self.calls, [("google", 0), ("uber", 1)])
        self.assertEqual(self.task_inputs[-1], {"destination": "12 Main Street"})

    async def test_branches_on_calendar_data(self):
        meeting, ride = self.meeting_tasks()
        meeting_type = ResultReference(task_id="meeting", field="meeting_type")
        ride.condition = ResultCondition(source=meeting_type, equals="in_person")
        link = Task(
            domain="reply",
            instruction="Here is your meeting link: $meeting_url",
            access="read",
            condition=ResultCondition(source=meeting_type, equals="online"),
            inputs_from=[
                InputBinding(name="meeting_url", source=ResultReference(task_id="meeting", field="meeting_url"))
            ],
        )
        plan = Plan(kind="tasks", tasks=[meeting, ride, link])
        text = "Look up a ride for an in-person meeting or show the online link."
        request = {"messages": [("user", text)]}

        graph = self.graph_with(
            plan, calendar_data={"meeting_type": "online", "meeting_url": "https://example.com/room"}
        )
        state = await graph.ainvoke(request, self.config)
        self.assertEqual(self.calls, [("google", 0)])
        self.assertIn(
            "Here is your meeting link: https://example.com/room", state["messages"][-1].content
        )

        graph = self.graph_with(
            plan, calendar_data={"meeting_type": "in_person", "address": "12 Main Street"}
        )
        state = await graph.ainvoke(request, self.config)
        self.assertEqual(self.calls, [("google", 0), ("uber", 1)])
        self.assertEqual(self.task_inputs[-1], {"destination": "12 Main Street"})
        self.assertEqual(state["messages"][-1].content, "Result from google\nResult from uber")

    async def test_missing_field_stops_before_dependent_agent(self):
        plan = Plan(kind="tasks", tasks=self.meeting_tasks())
        graph = self.graph_with(plan, calendar_data={})
        state = await graph.ainvoke(
            {"messages": [("user", "Find rides to my next meeting.")]}, self.config
        )
        self.assertEqual(self.calls, [("google", 0)])
        self.assertIn("A required result field is missing: address.", state["messages"][-1].content)

    def test_plan_rejects_forward_references(self):
        meeting, ride = self.meeting_tasks()
        with self.assertRaisesRegex(ValidationError, "Task meeting must appear before it is referenced"):
            Plan(kind="tasks", tasks=[ride, meeting])
