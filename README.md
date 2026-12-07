# Vietnamese Personal Assistant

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
