# Personal Assistant

## Directory Structure

```text
.
├── frontend/                      # Chainlit chat interface
├── backend/
│   ├── orchestrator/              # LangGraph agent that coordinates tasks and calls the Gemini API
│   ├── memory/                    # Personal memory
│   └── agents/
│       ├── home/                  # Home agent that connects to Home Assistant via MCP
│       ├── calendar_tasks/        # Calendar and tasks agent that connects to Google Calendar and Google Tasks via MCP
│       └── mobility/              # Mobility agent that uses a community-maintained Uber MCP server
├── evaluation/
│   ├── data/                      # Evaluation prompts
│   └── reports/                   # Evaluation results and reports
└── deploy/                        # Deployment configuration
```

## Orchestrator

Run `uv sync` from the repository root. Set `GOOGLE_API_KEY` for Gemini and
pass an available Gemini model ID to `gemini_planner`.
The orchestrator uses English for commands, clarification replies, and all
displayed messages.

```python
from langgraph.types import Command

from backend.orchestrator import gemini_planner, open_orchestrator

# Supply the three async domain adapters when wiring the app.
config = {"configurable": {"thread_id": conversation_id}}
async with open_orchestrator(
    planner=gemini_planner(model_id), home=home, google=google, uber=uber
) as graph:
    state = await graph.ainvoke(
        {"messages": [("user", "Check today's calendar, then turn off the living room lights")]},
        config,
    )
    # Keep the graph open while handling turns and resuming interruptions.
```

Each adapter implements `async (task, previous_results) -> TaskResult`. It
receives a `Task` with `domain`, `instruction`, `access`, and resolved
`task.inputs`. It also receives the results of the earlier steps that ran.
Limit `read` tasks to read-only tools. Return `ok` and an English `message`
for display. Include optional JSON-compatible `data` when a later step uses
structured fields. The actual MCP adapters live under `backend/agents/` and
still need to be wired in.

An `inputs_from` binding maps a named input to a `field` in the `data` returned
by an earlier `task_id`. For example, bind `destination` to the `address`
returned by a calendar step. A step with a `condition` runs only when its
referenced field equals the configured value. A skipped source also skips its
dependent steps. A required field missing from an executed step stops the
plan with an error. Steps run sequentially. A `domain="reply"` step renders
an English response with `$name` placeholders filled from its bound inputs.

If `state.get("__interrupt__")` is present, show the `message` in the first
interrupt's `.value`. Resume with `await graph.ainvoke(Command(resume=answer),
config)` using the same config. The answer is English text for `clarification` and a
boolean for `confirmation` (`True` runs the plan, `False` cancels it). Check
for another interrupt after resuming. On completion, the reply is in
`state["messages"][-1].content`. For progress, stream node updates with
`graph.astream(..., stream_mode="updates")` instead of calling `ainvoke`.

## Memory

`open_orchestrator()` stores conversation history and any pending clarification
or confirmation in `data/assistant.sqlite3` by default. Pass `database_path`
to use a different persistent file. Keep the graph open for the lifetime of
the app and process one invocation at a time per thread. After a restart,
open the same database and reuse the same `thread_id` to continue a
conversation. For tests, `build_orchestrator()` can still use an in-memory
checkpointer.

The planner includes recent history up to a target of 4,096 estimated input
tokens, including the system prompt. It always keeps the active request and
its clarification messages together, even if that request exceeds the target.
The full conversation remains available in SQLite.
