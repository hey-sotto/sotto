# sotto Orchestrator

A FastAPI service that exposes an OpenAI-compatible HTTP surface for the sotto
platform. It currently ships stubs for the agent loop and the chat/project
store so the wiring can be exercised end to end before the real
implementations land.

## Endpoints

| Method | Path                   | Description                                         |
| ------ | ---------------------- | --------------------------------------------------- |
| GET    | `/health`              | Liveness and version probe.                         |
| POST   | `/v1/chat/completions` | Chat completion. Stub that echoes the user message. |

## Requirements

- Python 3.13+
- [uv](https://docs.astral.sh/uv/) for dependency management

## Setup

```bash
cd server/orchestrator
uv sync --extra dev
```

## Running

```bash
uv run sotto-orchestrator
# or, with autoreload during development (keep --no-access-log: the access line
# carries the query string):
uv run uvicorn orchestrator.main:app --reload --no-access-log
```

The service listens on `http://127.0.0.1:8000`. Interactive API docs are
available at `http://127.0.0.1:8000/docs`.

### Quick check

```bash
curl http://127.0.0.1:8000/health

curl http://127.0.0.1:8000/v1/chat/completions \
  -H "content-type: application/json" \
  -d '{"model": "sotto-dev", "messages": [{"role": "user", "content": "hello"}]}'
```

## Development

Format and lint with ruff:

```bash
uv run ruff format .
uv run ruff check .
```

Run the test suite (httpx ASGITransport, no network or live server needed):

```bash
uv run pytest
```

## Evaluation

The `sotto-eval` CLI runs the sotto Evaluation suite (#379), a deterministic
model-fitness harness that scores a model tag against the real prompt
assembly, tool schemas, and agent loop rather than a generic benchmark. Run
`uv run sotto-eval --help` for the full flag list, or see
`docs/benchmarks/model-tiers.md` for what the suite measures and how to read
its output. `POST /v1/eval/run` exposes the same engine over NDJSON for the
mac-app's Models pane.

## Layout

```
server/orchestrator/
├── pyproject.toml
├── README.md
├── src/
│   └── orchestrator/
│       ├── __about__.py      # single source of truth for the version
│       ├── __init__.py
│       ├── agent.py          # agent-loop placeholder
│       ├── main.py           # FastAPI app and routes
│       ├── schemas.py        # OpenAI-compatible request/response models
│       └── store.py          # chat/project store interface + in-memory impl
└── tests/
    ├── test_chat.py
    └── test_health.py
```

## Replacing the stubs

- `agent.py`: implement the real planning and tool-invocation loop in
  `run_agent_turn`. The HTTP layer already passes the full message history.
- `store.py`: provide a database-backed `ChatStore` and construct it in
  `main.py` in place of `InMemoryChatStore`.
- `schemas.py`: extend the request and response models as more of the OpenAI
  surface is supported (streaming, tools, multiple choices).
