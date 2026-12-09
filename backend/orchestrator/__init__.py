from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal, NotRequired, TypedDict

from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.runnables import Runnable
from langchain_google_genai import ChatGoogleGenerativeAI
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command, interrupt
from pydantic import BaseModel, Field, model_validator

from backend.memory.context import build_planner_context
from backend.memory.sqlite import open_conversation_history


class Task(BaseModel):
    domain: Literal["home", "google", "uber"]
    instruction: str = Field(min_length=1)
    access: Literal["read", "write"]


class Plan(BaseModel):
    kind: Literal["tasks", "clarification", "reply"]
    tasks: list[Task] = Field(default_factory=list)
    message: str = ""

    @model_validator(mode="after")
    def validate_contents(self) -> "Plan":
        if self.kind == "tasks" and self.tasks and not self.message:
            return self
        if self.kind != "tasks" and not self.tasks and self.message.strip():
            return self
        raise ValueError("A plan must contain either a task list or an English message.")


class TaskResult(TypedDict):
    """An agent outcome with an English message ready to display."""

    ok: bool
    message: str


type DomainAgent = Callable[[Task, Sequence[TaskResult]], Awaitable[TaskResult]]


class OrchestratorState(MessagesState):
    tasks: list[dict[str, str]]
    results: list[TaskResult]
    question: str
    request_start_index: NotRequired[int]


PLANNER_PROMPT = """You plan tasks for a personal assistant that receives requests in English.
Read the current request and use the conversation history as context. Plan only
for the current request and avoid repeating tasks from earlier turns.
Treat clarification answers as part of the request they clarify.
Split the request into tasks in the order the user specified or as required by
task dependencies.
- home: smart home devices via Home Assistant.
- google: Google Calendar events and Google Tasks items.
- uber: Uber ride lookups and ride actions.
Assign each task to one domain and preserve the user's conditions and details.
Write all task instructions and user-facing messages in English, including
clarification questions and replies. Preserve names, addresses, and identifiers
as given. Make each instruction clear enough for the agent to execute and for
the user to review.
Use read only for lookups. Mark every state-changing task as write, including
controlling devices, editing calendar events, and booking or canceling rides.
When you have enough information, return kind=tasks, a task list, and an empty
message. If a task depends on the result of an earlier step, state that in its
instruction.
When essential information is missing, return kind=clarification, an empty task
list, and a question in message.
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
) -> CompiledStateGraph:
    agents = {"home": home, "google": google, "uber": uber}

    def start_request(state: OrchestratorState) -> dict[str, int]:
        return {"request_start_index": max(0, len(state["messages"]) - 1)}

    async def plan(state: OrchestratorState) -> Command[
        Literal["clarify", "confirm", "execute", "__end__"]
    ]:
        # Older checkpoints can resume a clarification without a saved request boundary.
        context = build_planner_context(
            PLANNER_PROMPT, state["messages"], state.get("request_start_index", 0)
        )
        decision: Plan = await planner.ainvoke(context)
        update: dict[str, object] = {"tasks": [], "results": [], "question": ""}
        if decision.kind == "clarification":
            update["question"] = decision.message
            return Command(update=update, goto="clarify")
        if decision.kind == "reply":
            update["messages"] = [AIMessage(content=decision.message)]
            return Command(update=update, goto=END)

        update["tasks"] = [task.model_dump() for task in decision.tasks]
        needs_confirmation = any(task.access == "write" for task in decision.tasks)
        return Command(update=update, goto="confirm" if needs_confirmation else "execute")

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
        steps = "\n".join(f"- {task['instruction']}" for task in state["tasks"])
        question = f"Do you want to proceed with these steps?\n{steps}"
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
        task = Task.model_validate(state["tasks"][len(previous)])
        result = await agents[task.domain](task, tuple(previous))
        results = [*previous, result]

        if result["ok"] and len(results) < len(state["tasks"]):
            return Command(update={"results": results}, goto="execute")

        reply = "\n".join(item["message"] for item in results)
        if not result["ok"] and len(results) < len(state["tasks"]):
            reply += "\nThe remaining steps were skipped."
        return Command(
            update={"results": results, "messages": [AIMessage(content=reply)]}, goto=END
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
    async with open_conversation_history(database_path) as checkpointer:
        yield build_orchestrator(
            planner=planner,
            home=home,
            google=google,
            uber=uber,
            checkpointer=checkpointer,
        )
