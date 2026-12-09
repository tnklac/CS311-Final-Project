# Personal Assistant

The assistant uses Gemini to turn a request into a plan and LangGraph to
coordinate the work. The backend is designed to connect to Home Assistant,
Google Calendar and Tasks, and Uber through MCP adapters. SQLite keeps
conversation history and allows a paused workflow to resume.

## Setup

From the repository root, run `uv sync` with Python 3.14 or later. Set
`GOOGLE_API_KEY` and choose a Gemini model ID available to your account.
Working integrations require the three async MCP adapters to be supplied
by the application.

## Usage

Open the graph for the lifetime of your app and reuse the same `thread_id`
for each conversation. This example shows one read-only request.

```python
from backend.orchestrator import gemini_planner, open_orchestrator


async def run_example(model_id, home, google, uber):
    config = {"configurable": {"thread_id": "example-chat"}}
    async with open_orchestrator(
        planner=gemini_planner(model_id), home=home, google=google, uber=uber
    ) as graph:
        return await graph.ainvoke(
            {"messages": [("user", "Show today's calendar.")]},
            config,
        )
```

If the graph pauses, show the prompt and resume with
`graph.ainvoke(Command(resume=answer), config)` using the same conversation
configuration. Import `Command` from `langgraph.types`. Send text for a
clarification and a boolean for a confirmation. After completion, read the
reply from `state["messages"][-1].content`.

The default database is `data/assistant.sqlite3`. After a restart, use the same
database and conversation ID to continue. Pass `database_path` to choose
another file.

To run the workflow tests with simulated adapters:

```bash
uv run python -m unittest discover -s backend/orchestrator -v
```

## Component documentation

- [Orchestrator behavior and use cases](backend/orchestrator/README.md)
- [Conversation memory and SQLite schemas](backend/memory/README.md)
- [End-to-end workflow](docs/orchestrator-and-memory.md)
