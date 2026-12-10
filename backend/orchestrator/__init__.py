from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from string import Template
from typing import Literal, NotRequired, TypedDict

from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.runnables import Runnable
from langchain_google_genai import ChatGoogleGenerativeAI
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command, interrupt
from pydantic import BaseModel, Field, JsonValue, PrivateAttr, model_validator

from backend.memory.context import build_planner_context
from backend.memory.semantic import SemanticMemory, open_semantic_memory
from backend.memory.sqlite import open_conversation_history


class ResultReference(BaseModel):
    task_id: str = Field(min_length=1)
    field: str = Field(min_length=1)


class InputBinding(BaseModel):
    name: str = Field(min_length=1)
    source: ResultReference


class ResultCondition(BaseModel):
    source: ResultReference
    equals: str | bool | int | float | None


class Task(BaseModel):
    domain: Literal["home", "google", "uber", "reply"]
    instruction: str = Field(min_length=1)
    access: Literal["read", "write"]
    id: str = ""
    inputs_from: list[InputBinding] = Field(default_factory=list)
    condition: ResultCondition | None = None
    _inputs: dict[str, JsonValue] = PrivateAttr(default_factory=dict)

    @property
    def inputs(self) -> dict[str, JsonValue]:
        """Named inputs resolved by the graph for the adapter at execution time."""
        return self._inputs

    def references(self) -> list[ResultReference]:
        references = [binding.source for binding in self.inputs_from]
        if self.condition is not None:
            references.append(self.condition.source)
        return references

    @model_validator(mode="after")
    def validate_inputs(self) -> "Task":
        names = {binding.name for binding in self.inputs_from}
        if len(names) != len(self.inputs_from):
            raise ValueError("A task must use distinct input names.")
        if self.domain == "reply":
            template = Template(self.instruction)
            if self.access != "read" or not template.is_valid():
                raise ValueError("A reply step must be read-only and use a valid template.")
            if set(template.get_identifiers()) != names:
                raise ValueError("A reply step must bind every named placeholder in its template.")
        return self


class Plan(BaseModel):
    kind: Literal["tasks", "clarification", "reply"]
    tasks: list[Task] = Field(default_factory=list)
    message: str = ""

    @model_validator(mode="after")
    def validate_contents(self) -> "Plan":
        if self.kind == "tasks" and self.tasks and not self.message:
            earlier_ids: set[str] = set()
            for task in self.tasks:
                if task.id in earlier_ids:
                    raise ValueError(f"Duplicate task ID: {task.id}.")
                for reference in task.references():
                    if reference.task_id not in earlier_ids:
                        raise ValueError(f"Task {reference.task_id} must appear before it is referenced.")
                if task.id:
                    earlier_ids.add(task.id)
            return self
        if self.kind != "tasks" and not self.tasks and self.message.strip():
            return self
        raise ValueError("A plan must contain either a task list or an English message.")


class TaskResult(TypedDict):
    """An agent outcome with an English message ready to display."""

    ok: bool
    message: str
    data: NotRequired[dict[str, JsonValue]]


type DomainAgent = Callable[[Task, Sequence[TaskResult]], Awaitable[TaskResult]]


class OrchestratorState(MessagesState):
    tasks: list[dict[str, object]]
    results: list[TaskResult]
    question: str
    request_start_index: NotRequired[int]
    next_task_index: NotRequired[int]
    task_result_indices: NotRequired[dict[str, int]]


PLANNER_PROMPT = """You plan tasks for a personal assistant that receives requests in English.
Read the current request and use the conversation history as context. Plan only
for the current request and avoid repeating tasks from earlier turns.
Treat clarification answers as part of the request they clarify.
Split the request into tasks in the order the user specified or as required by
task dependencies.
- home: smart home devices via Home Assistant.
- google: Google Calendar events and Google Tasks items.
- uber: Uber ride lookups and ride actions.
Assign each action to one domain and preserve the user's conditions and details.
Write all task instructions and user-facing messages in English, including
clarification questions and replies. Preserve names, addresses, and identifiers
as given. Make each instruction clear enough for the agent to execute and for
the user to review.
Use read only for lookups. Mark every state-changing task as write, including
controlling devices, editing calendar events, and booking or canceling rides.
When you have enough information, return kind=tasks, a task list, and an empty
message. Give each task a short unique id. For a task that needs data from an
earlier task, use inputs_from. Each entry has a name and a source with task_id
and field. Tell the source agent in its instruction to return the field in
structured result data. For example, bind the ride input destination to the
address field returned by an earlier calendar task.
For conditional actions, add condition with a source and an equals value.
Use the same source field with different expected values for alternative
branches. Describe the condition in the instruction so the user can review it.
Use domain=reply and access=read to display a branch's result without calling
an agent. Its instruction is the exact English response. Bind any values used
by placeholders such as $meeting_url through inputs_from. Write $$ for a
literal dollar sign.
When essential information is missing, return kind=clarification, an empty task
list, and a question in message. Complete plans run as soon as required details
are available. Use clarification only to ask for missing information.
For requests outside the three domains, return kind=reply, an empty task list,
and a response in message.
"""


def gemini_planner(model: str) -> Runnable:
    return ChatGoogleGenerativeAI(model=model).with_structured_output(
        Plan, method="json_schema"
    )


def build_orchestrator(
    *,
    planner: Runnable,
    home: DomainAgent,
    google: DomainAgent,
    uber: DomainAgent,
    checkpointer: BaseCheckpointSaver | None = None,
    semantic_memory: SemanticMemory | None = None,
) -> CompiledStateGraph:
    agents = {"home": home, "google": google, "uber": uber}

    def start_request(state: OrchestratorState) -> dict[str, int]:
        return {"request_start_index": max(0, len(state["messages"]) - 1)}

    async def plan(state: OrchestratorState) -> Command[
        Literal["clarify", "execute", "__end__"]
    ]:
        # Older checkpoints can resume a clarification without a saved request boundary.
        messages = state["messages"]
        request_start = state.get("request_start_index", 0)
        update: dict[str, object] = {
            "tasks": [],
            "results": [],
            "question": "",
            "next_task_index": 0,
            "task_result_indices": {},
        }
        saved_places = None
        if semantic_memory is not None:
            active_request = messages[request_start:]
            user_texts = [
                message.content for message in active_request
                if isinstance(message, HumanMessage) and isinstance(message.content, str)
            ]
            if len(active_request) == len(user_texts) == 1:
                reply = await semantic_memory.apply_place_command(user_texts[0])
                if reply is not None:
                    update["messages"] = [AIMessage(content=reply)]
                    return Command(update=update, goto=END)
            saved_places = await semantic_memory.find_places("\n".join(user_texts))

        context = build_planner_context(PLANNER_PROMPT, messages, request_start, saved_places)
        decision: Plan = await planner.ainvoke(context)
        if decision.kind == "clarification":
            update["question"] = decision.message
            return Command(update=update, goto="clarify")
        if decision.kind == "reply":
            update["messages"] = [AIMessage(content=decision.message)]
            return Command(update=update, goto=END)

        update["tasks"] = [task.model_dump() for task in decision.tasks]
        return Command(update=update, goto="execute")

    def clarify(state: OrchestratorState) -> Command[Literal["clarify", "plan"]]:
        question = state["question"]
        reply = interrupt({"kind": "clarification", "message": question})
        if not isinstance(reply, str) or not reply.strip():
            return Command(goto="clarify")
        return Command(
            update={
                "messages": [AIMessage(content=question), HumanMessage(content=reply.strip())]
            },
            goto="plan",
        )

    def confirm(state: OrchestratorState) -> Command[Literal["confirm", "execute", "__end__"]]:
        # Resume confirmation checkpoints created before complete plans ran automatically.
        steps = []
        for raw_task in state["tasks"]:
            task = Task.model_validate(raw_task)
            description = task.instruction
            if task.condition is not None:
                source = task.condition.source
                description += (
                    f" (only if {source.field} from {source.task_id} is {task.condition.equals!r})"
                )
            steps.append(f"- {description}")
        question = "Do you want to proceed with these steps?\n" + "\n".join(steps)
        approved = interrupt(
            {"kind": "confirmation", "message": question, "tasks": state["tasks"]}
        )
        if not isinstance(approved, bool):
            return Command(goto="confirm")
        answer = "Confirmed." if approved else "Cancel."
        messages = [AIMessage(content=question), HumanMessage(content=answer)]
        if approved:
            return Command(update={"messages": messages}, goto="execute")
        messages.append(AIMessage(content="The request was canceled."))
        return Command(update={"messages": messages}, goto=END)

    async def execute(state: OrchestratorState) -> Command[Literal["execute", "__end__"]]:
        previous = state["results"]
        # Older checkpoints completed one task for each result they saved.
        index = state.get("next_task_index", len(previous))
        indices = state.get("task_result_indices", {})
        task = Task.model_validate(state["tasks"][index])

        def read_field(reference: ResultReference) -> JsonValue:
            source_result = previous[indices[reference.task_id]]
            return source_result.get("data", {})[reference.field]

        result: TaskResult | None = None
        # A skipped source also skips steps that depend on it.
        should_run = all(reference.task_id in indices for reference in task.references())
        if should_run:
            try:
                if task.condition is not None:
                    value = read_field(task.condition.source)
                    expected = task.condition.equals
                    should_run = type(value) is type(expected) and value == expected
                if should_run:
                    task._inputs = {
                        binding.name: read_field(binding.source) for binding in task.inputs_from
                    }
            except KeyError as error:
                result = {
                    "ok": False,
                    "message": f"A required result field is missing: {error.args[0]}.",
                }

        if should_run and result is None:
            if task.domain == "reply":
                message = Template(task.instruction).substitute(task.inputs)
                result = {"ok": True, "message": message}
            else:
                result = await agents[task.domain](task, tuple(previous))

        results = previous if result is None else [*previous, result]
        if result is not None and task.id:
            indices = {**indices, task.id: len(previous)}
        next_index = index + 1
        update: dict[str, object] = {
            "results": results,
            "next_task_index": next_index,
            "task_result_indices": indices,
        }
        has_more = next_index < len(state["tasks"])
        failed = result is not None and not result["ok"]

        if not failed and has_more:
            return Command(update=update, goto="execute")

        reply = "\n".join(item["message"] for item in results) or "No steps matched the conditions."
        if failed and has_more:
            reply += "\nThe remaining steps were skipped."
        return Command(
            update={**update, "messages": [AIMessage(content=reply)]}, goto=END
        )

    return (
        StateGraph(OrchestratorState, input_schema=MessagesState)
        .add_node("start_request", start_request)
        .add_node("plan", plan)
        .add_node("clarify", clarify)
        .add_node("confirm", confirm)
        .add_node("execute", execute)
        .add_edge(START, "start_request")
        .add_edge("start_request", "plan")
        .compile(checkpointer=checkpointer if checkpointer is not None else InMemorySaver())
    )


@asynccontextmanager
async def open_orchestrator(
    *,
    planner: Runnable,
    home: DomainAgent,
    google: DomainAgent,
    uber: DomainAgent,
    database_path: str | Path = "data/assistant.sqlite3",
) -> AsyncIterator[CompiledStateGraph]:
    async with (
        open_conversation_history(database_path) as checkpointer,
        open_semantic_memory(database_path) as semantic_memory,
    ):
        yield build_orchestrator(
            planner=planner,
            home=home,
            google=google,
            uber=uber,
            checkpointer=checkpointer,
            semantic_memory=semantic_memory,
        )
