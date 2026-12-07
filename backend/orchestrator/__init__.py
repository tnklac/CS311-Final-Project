import re
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal, TypedDict

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.runnables import Runnable
from langchain_google_genai import ChatGoogleGenerativeAI
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command, interrupt
from pydantic import BaseModel, Field, model_validator

from backend.memory.sqlite import PlaceMemory, open_memory


class Task(BaseModel):
    domain: Literal["home", "google", "uber"]
    instruction: str = Field(min_length=1)
    access: Literal["read", "write"]


class Plan(BaseModel):
    kind: Literal["tasks", "clarification", "reply", "save_place", "get_place"]
    tasks: list[Task] = Field(default_factory=list)
    message: str = ""
    place_name: str = ""
    address: str = ""

    @model_validator(mode="after")
    def validate_contents(self) -> "Plan":
        has_name = bool(self.place_name.strip())
        has_address = bool(self.address.strip())
        match self.kind:
            case "save_place":
                valid = not self.tasks and not self.message and has_name and has_address
            case "get_place":
                valid = not self.tasks and not self.message and has_name and not has_address
            case "tasks":
                valid = bool(self.tasks) and not self.message and not has_name and not has_address
            case "clarification" | "reply":
                valid = (
                    not self.tasks and bool(self.message.strip()) and not has_name and not has_address
                )
        if not valid:
            raise ValueError(f"Invalid fields for a {self.kind} plan.")
        return self


class TaskResult(TypedDict):
    """An agent outcome with an English message ready to display."""

    ok: bool
    message: str


type DomainAgent = Callable[[Task, Sequence[TaskResult]], Awaitable[TaskResult]]


class OrchestratorState(MessagesState):
    tasks: list[dict[str, str]]
    results: list[TaskResult]
    question: str


PLANNER_PROMPT = """You plan tasks for a personal assistant that receives requests in English.
Read the current request and use the conversation history as context. Plan only
for the current request and avoid repeating tasks from earlier turns.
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
For a standalone request to remember or update a named place, return
kind=save_place with place_name and the exact address given by the user. Save
only when the user explicitly asks to remember or update the place. Ask for
any missing name or address. For a standalone request for a saved address,
return kind=get_place with place_name and an empty address. For both kinds,
leave tasks and message empty. If the user combines a request to save a place
with another action, ask which one to handle first.
When a task needs a saved address, put {{place:NAME}} in the task instruction
where the address belongs. Replace NAME with the plain place name, for example
{{place:office}} for 'my office'. Use this placeholder even if an old address
appears in the conversation history. Use a concrete address supplied for the
current request as given. Leave place_name and address empty for all other kinds.
For any other request outside the three domains, return kind=reply, an empty
task list, and a response in message.
"""

PLACE_REFERENCE = re.compile(r"\{\{place:([^{}\n]+)\}\}")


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
    places: PlaceMemory | None = None,
) -> CompiledStateGraph:
    agents = {"home": home, "google": google, "uber": uber}

    async def plan(state: OrchestratorState) -> Command[
        Literal["clarify", "confirm", "execute", "__end__"]
    ]:
        decision: Plan = await planner.ainvoke(
            [SystemMessage(content=PLANNER_PROMPT), *state["messages"]]
        )
        update: dict[str, object] = {"tasks": [], "results": [], "question": ""}
        if decision.kind == "clarification":
            update["question"] = decision.message
            return Command(update=update, goto="clarify")
        if decision.kind == "reply":
            update["messages"] = [AIMessage(content=decision.message)]
            return Command(update=update, goto=END)
        if decision.kind in {"save_place", "get_place"}:
            name = decision.place_name.strip()
            if places is None:
                reply = "Saved places are unavailable in this session."
            elif decision.kind == "save_place":
                await places.save(name, decision.address)
                reply = f"Saved {name} as {decision.address.strip()}."
            else:
                address = await places.get(name)
                reply = (
                    f"The saved address for {name} is {address}."
                    if address is not None
                    else f"No address is saved for {name}."
                )
            update["messages"] = [AIMessage(content=reply)]
            return Command(update=update, goto=END)

        saved_addresses: dict[str, str] = {}
        tasks = [task.model_dump() for task in decision.tasks]
        for task in tasks:
            instruction = task["instruction"]
            for name in PLACE_REFERENCE.findall(instruction):
                if name in saved_addresses:
                    continue
                address = await places.get(name) if places is not None else None
                if address is None:
                    update["question"] = f"What address should I use for {name.strip()}?"
                    return Command(update=update, goto="clarify")
                saved_addresses[name] = address
            task["instruction"] = PLACE_REFERENCE.sub(
                lambda match: saved_addresses[match[1]], instruction
            )

        update["tasks"] = tasks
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
        .add_node("plan", plan)
        .add_node("clarify", clarify)
        .add_node("confirm", confirm)
        .add_node("execute", execute)
        .add_edge(START, "plan")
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
    async with open_memory(database_path) as (checkpointer, places):
        yield build_orchestrator(
            planner=planner,
            home=home,
            google=google,
            uber=uber,
            checkpointer=checkpointer,
            places=places,
        )
