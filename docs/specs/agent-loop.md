# Sotto Contract: Agent Loop and Model Client

> Status: living contract. This document is the source of truth for the agent loop and the model-client abstraction. It will change as the implementation lands. When code and this doc disagree, fix one of them in the same PR. Last revised June 2026.

This spec defines the boundary that lets Sotto's orchestrator reason, stream, and call tools without ever requiring a GPU in CI. It replaces the echo placeholder in `server/orchestrator/src/orchestrator/agent.py` with a real, streaming, tool-dispatching agent loop, and it pins down the `ModelClient` interface plus the deterministic fake used in tests.

Two independent agents should be able to implement the two sides of this contract (the loop and a model backend, or the loop and the app transport) and produce compatible code from this document alone. Where that requires exact field names, wire shapes, and ordering, they are given here.

## 1. Scope

In scope:

- The `ModelClient` protocol and its mockable boundary (no GPU, no network in CI).
- The agent loop that replaces `run_agent_turn`, including streaming token output and the tool-call dispatch loop.
- Inside-out prompt assembly: system, enabled tools plus disabled catalog, project instructions, memories, RAG chunks, recent window.
- Tier routing across the Gemma 4 sizes (26B default, 31B quality, E4B fallback).
- The deterministic scripted fake model used by tests on both sides of the contract.
- The OpenAI-compatible streaming wire format the loop emits, including how client-executed tool calls round-trip.

Out of scope (covered by sibling specs, referenced where they touch this one):

- The `ChatStore` SQLite/Postgres contract and Alembic migrations. See the store spec. This loop reads history through `ChatStore` and is agnostic to the backend.
- The iroh sidecar daemon and peer allowlist. See the transport spec. This loop assumes an already-authenticated, framed byte stream; the FastAPI surface here runs behind that stream.
- RAG indexing and embedding (sqlite-vec / pgvector). This loop consumes a `Retriever` port and does not own the index.
- STT and TTS. The loop is text in, text and tool calls out. Audio is upstream and downstream of it.

## 2. Where each piece runs

```
phone (Kotlin app)                 Mac orchestrator (Python)            model backend
------------------                 -------------------------            -------------
ToolExecutor (client tools)        agent loop  ────────────────►  ModelClient.stream()
  SMS / alarm / intent / Shizuku     PromptAssembler                  Ollama  /api/chat (think:false)
ApiClient over iroh  ◄───SSE────►    ModelRouter (tier -> tag)        MLX server (hot path)
                                     ToolDispatcher                   ScriptedModelClient (CI)
                                       server tools: RAG, web search
                                     ChatStore (SQLite / Postgres)
```

Key consequence: client tools (SMS, alarms, Shizuku) execute on the phone, not on the Mac. The orchestrator surfaces those calls to the app and pauses the turn until the app sends results back. Server tools (RAG retrieval, web search) execute inside the orchestrator and are invisible to the app. Section 8 specifies both loops.

## 3. Core data types

All types below live in `orchestrator/model/types.py` (new module) unless noted. They are plain dataclasses or `Protocol`s, framework-free, importable without pulling in FastAPI or any model backend. Python 3.13+, modern typing.

### 3.1 Messages

```python
type Role = Literal["system", "user", "assistant", "tool"]

@dataclass(slots=True)
class ToolCall:
    """A single tool invocation the model asked for."""
    id: str                       # stable id, echoed back on the matching tool result
    name: str                     # tool name, must match a ToolSpec.name
    arguments: dict[str, Any]     # decoded JSON object; never a raw string at this layer

@dataclass(slots=True)
class ModelMessage:
    role: Role
    content: str | None = None              # None is valid for an assistant turn that only calls tools
    tool_calls: list[ToolCall] = field(default_factory=list)  # only on role == "assistant"
    tool_call_id: str | None = None         # only on role == "tool"; matches ToolCall.id
    name: str | None = None                 # only on role == "tool"; the tool name
```

Note: the existing `orchestrator/store.Message` (role, content, created_at) is the persisted form. The loop maps `store.Message` to `ModelMessage` when assembling, and persists assistant output back as `store.Message`. Tool-call and tool-result messages are persisted too so a resumed turn replays correctly; the store spec adds the columns. Until then the loop keeps the in-flight `ModelMessage` list in memory for the duration of a turn.

### 3.2 Tools

```python
type ToolExecutor = Literal["server", "client"]
type RiskTier = Literal["low", "med", "high"]

@dataclass(slots=True)
class ToolSpec:
    name: str
    description: str                 # one line; used both as the function description and the disabled-catalog blurb
    parameters: dict[str, Any]       # JSON Schema object, OpenAI function-parameters shape
    executor: ToolExecutor           # "server" runs in the orchestrator; "client" runs on the phone
    risk: RiskTier = "low"
    enabled: bool = True             # disabled tools are catalog-only, never callable (see 7.2)
```

`parameters` is a JSON Schema object exactly as OpenAI / Ollama expect under `tools[].function.parameters`. Example:

```json
{
  "type": "object",
  "properties": {
    "to": {"type": "string", "description": "recipient phone number in E.164"},
    "body": {"type": "string", "description": "message text"}
  },
  "required": ["to", "body"]
}
```

### 3.3 Streaming events from the model client

The `ModelClient` normalizes every backend into one event stream. Backends differ (Ollama `/api/chat` returns whole argument objects; the OpenAI-compatible path streams argument fragments as strings). Normalization is the adapter's job, not the loop's. The loop only ever sees these:

```python
@dataclass(slots=True)
class TextDelta:
    text: str                       # one token or a token run; concatenation yields the full content

@dataclass(slots=True)
class ToolCallEmitted:
    call: ToolCall                  # emitted once, fully assembled, arguments already JSON-decoded

@dataclass(slots=True)
class Completed:
    finish_reason: Literal["stop", "tool_calls", "length", "error"]
    usage: Usage                    # reuse orchestrator.schemas.Usage

type ModelEvent = TextDelta | ToolCallEmitted | Completed
```

Ordering guarantee from any `ModelClient`: zero or more `TextDelta`, then zero or more `ToolCallEmitted`, then exactly one `Completed`, in that order, for a single `stream()` call. A turn that only calls tools yields no `TextDelta`. If `finish_reason == "tool_calls"` there is at least one `ToolCallEmitted`. The loop must not assume text and tool calls interleave.

### 3.4 Request to the model client

```python
type ModelTier = Literal["fast", "quality", "edge"]

@dataclass(slots=True)
class ModelRequest:
    model: str                      # resolved backend tag, e.g. the value the router produced
    messages: list[ModelMessage]
    tools: list[ToolSpec]           # only enabled tools; disabled ones are already folded into the system prompt
    temperature: float = 0.7
    top_p: float = 0.95
    max_tokens: int | None = None
    stop: list[str] = field(default_factory=list)
    seed: int | None = None         # set in tests for reproducibility; backends pass it through
```

## 4. The ModelClient protocol (the mockable boundary)

```python
class ModelClient(Protocol):
    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelEvent]:
        """Stream a single model completion as normalized events.

        Must yield events in the order defined in 3.3 and must be cancellable:
        if the consumer stops iterating, the implementation tears down any
        backend connection promptly (the turn was abandoned, e.g. a barge-in).
        """
        ...

    async def health(self) -> bool:
        """True if the backend is reachable and the routed models are loaded."""
        ...
```

This protocol is the single seam that keeps CI GPU-free. Nothing above this line knows whether tokens came from a Mac running Ollama or from a Python list. Rules that make the seam real:

- The agent loop, prompt assembler, router, and dispatcher depend only on `ModelClient`, never on a concrete backend, never on `httpx`, never on an Ollama symbol.
- The concrete `OllamaModelClient` (and a later `MlxModelClient`) live in `orchestrator/model/backends/` and are constructed only in `main.py` wiring and in integration tests marked `@pytest.mark.gpu`. Those markers are deselected by default in CI.
- Unit tests and the default test suite construct a `ScriptedModelClient` (Section 9). No network, no model, fully deterministic.

### 4.1 OllamaModelClient (reference backend, not exercised in CI)

Talks to Ollama's **native** endpoint `POST {OLLAMA_HOST}/api/chat` with `stream: true` and **`think: false`**, not the OpenAI-compatible `/v1/chat/completions`. Native is required because Gemma 4 reasons for hundreds of tokens before any content and **no field on Ollama's OpenAI endpoint disables that** (`think`, `reasoning_effort`, `reasoning`, and `chat_template_kwargs` were all measured to have no effect); only the native `think` flag does, cutting first-content-token from seconds to tens of milliseconds (docs/benchmarks/model-tiers.md). Reasoning is disabled unconditionally: it is not a user-selectable option, since a turn that stalls seconds before speaking is never the intended behavior. It maps:

- request `messages`, `tools`, `model` and (`temperature`, `top_p`, `num_predict` from `max_tokens`, `stop`, `seed` under `options`) to the native body. Native messages differ from OpenAI: tool-call `arguments` are a JSON **object** (not a stringified JSON), an assistant tool-call turn carries `content: ""` (not null), and a tool result is correlated by `tool_name` (not `tool_call_id`); the OpenAI shape is rejected with HTTP 400.
- streamed chunks `message.content` to `TextDelta`.
- streamed `message.tool_calls[]` (whole objects, `function.arguments` already an object, `id` supplied by native or synthesized when absent) to `ToolCallEmitted`. No fragment reassembly.
- the terminal `done: true` chunk to `Completed`: finish reason is `tool_calls` when any call was emitted, else `done_reason` mapped (`stop`/`length`, any other treated as error), with usage from `prompt_eval_count`/`eval_count`.

The other native `/api/*` endpoints carry model management (tags/ps/generate/pull) and `/v1/models` carries health. `OLLAMA_HOST` defaults to `http://127.0.0.1:11434` on the native Mac and `http://host.docker.internal:11434` in the Mac container variant, per the deploy section of the design; it may also be an observability proxy that forwards `/api/*` and `/v1/*`.

## 5. Tier routing

Three tiers map to Gemma 4 sizes. The router is the only place that knows concrete model tags, so when the real tags are verified (see Section 12) exactly one table changes.

```python
class ModelRouter:
    def __init__(self, tags: dict[ModelTier, str]) -> None: ...
    def resolve(self, tier: ModelTier) -> str: ...          # tier -> backend tag
    def choose(self, ctx: "TurnContext") -> ModelTier: ...   # routing policy
```

Default tag table (placeholders until verified, loaded from config, never hard-coded in the loop):

| Tier | Role | Placeholder tag | Notes |
| --- | --- | --- | --- |
| `fast` | Conversational default, 26B MoE, 3.8B active | `gemma4:26b` | The everyday model. Low latency. |
| `quality` | 31B Dense, harder reasoning and tool planning | `gemma4:31b` | A bit more latency. |
| `edge` | On-device E4B fallback | `gemma4:e4b` | Runs on the phone, not the Mac. See below. |

Routing policy `choose`, in order, first match wins:

1. Explicit override: if the request carried a tier (the app's model picker, FIG: setup screen), honor it.
2. Quality triggers: route `quality` when the turn has any enabled tool with `risk == "high"`, or the assembled prompt exceeds a configurable token budget, or the most recent user message matches a configurable "hard task" heuristic (length and keyword based; keep it dumb and documented, not a model call).
3. Otherwise `fast`.

The `edge` tier is the client-side safety net: when the iroh link is down, the app serves Thinking from the on-device E4B model and never reaches this orchestrator. The orchestrator therefore does not serve `edge` itself; the tier exists in the enum and table so the app and the loop share one vocabulary, and so a future on-Mac small model could fill it. The orchestrator MUST NOT route a live request to `edge`; if asked, it falls back to `fast` and records a warning.

## 6. The agent loop replaces the echo

New public surface in `agent.py`. The streaming generator is the primary API; a buffered wrapper preserves the current non-streaming call site in `main.py` until the SSE surface lands.

```python
@dataclass(slots=True)
class TurnContext:
    chat_id: str
    project_id: str | None
    history: list[ModelMessage]          # chronological, includes the just-received user message
    enabled_tools: list[ToolSpec]        # callable; passed to the model as functions
    disabled_tools: list[ToolSpec]       # catalog-only; folded into the system prompt
    project_instructions: str | None = None
    memories: list[str] = field(default_factory=list)     # future; empty until the memory release
    rag_chunks: list["RagChunk"] = field(default_factory=list)
    tier_override: ModelTier | None = None
    max_tool_iterations: int = 8         # guards the server-side inner loop
    now: datetime | None = None          # tz-aware turn instant for the current-context block (section 7)

async def run_agent_turn(
    ctx: TurnContext,
    *,
    client: ModelClient,
    router: ModelRouter,
    assembler: "PromptAssembler",
    dispatcher: "ToolDispatcher",
) -> AsyncIterator["AgentEvent"]:
    """Drive one assistant turn, streaming events to the caller."""
    ...

async def run_agent_turn_buffered(ctx, *, client, router, assembler, dispatcher) -> str:
    """Collect the streamed assistant text into one string. Compatibility shim."""
    ...
```

`AgentEvent` is what `main.py` translates to the wire (Section 8.1):

```python
@dataclass(slots=True)
class AssistantTextDelta:
    text: str

@dataclass(slots=True)
class ClientToolCallRequested:
    call: ToolCall                       # a client-executor tool the phone must run

@dataclass(slots=True)
class TurnCompleted:
    finish_reason: Literal["stop", "tool_calls", "length", "error"]
    usage: Usage

type AgentEvent = AssistantTextDelta | ClientToolCallRequested | TurnCompleted
```

## 7. Inside-out prompt assembly

`PromptAssembler.build(ctx: TurnContext, *, model: str | None = None) -> tuple[list[ModelMessage], list[ToolSpec]]` returns the message list and the enabled tool specs to attach. It composes from the inside out, exactly the order in the design's "How a turn is assembled":

1. System prompt (base persona and rules).
   - The model's notes, if its tag has a notes file: a `## Notes for this model` block of at most 120 words, placed directly after the persona (text or voice) and before the current-context block. `run_agent_turn` resolves the tier to a tag first and passes it as `model`; with `model=None`, or a tag with no notes file, the block is absent and the prompt is exactly what it was without this feature.
2. The current-context block: a plain statement that the model has no live access to the
   internet or external services except through this turn's tools, and a lookup-preference
   policy telling the model to answer common knowledge directly but use a lookup tool
   (rather than guess) for anything specific, recent, or uncertain. It is present only
   when `ctx.now` is set (a caller-supplied, timezone-aware instant; the assembler never
   reads the system clock itself). The clock itself is **not** in this block: it is put at
   the start of the latest user message as `[Current time: <weekday>, <date>, <HH:MM>
   <zone>]`, in the request only, never in stored history. A value that changes every
   minute anywhere in the system message makes the backend re-read the whole prompt and
   history behind it (measured on the fast tier: a follow-up turn in a new minute spent
   1.3 s in prompt evaluation, against 0.16 s with the stamp on the user turn), so the
   system message must stay byte-identical from turn to turn. When the window holds no
   user message, the stamp falls back to the end of this block.
3. Enabled tools as callable functions (returned separately, attached to `ModelRequest.tools`), plus the disabled tools as a visible-only catalog appended to the system message text.
4. Project instructions, if the chat belongs to a project.
5. Global memories, if any (future; empty list until that release).
6. Retrieved RAG chunks from project files or past chats.
7. The recent message window (the sliding window over `ctx.history`).

The single system `ModelMessage` carries blocks 1 through 6 as labeled sections; block 7 becomes the trailing `user`/`assistant`/`tool` messages. Concretely:

```
[system]  <persona + rules>
          ## Notes for this model                  # omitted when the model has no notes file
          <notes text>
          ## Current context
          <where the time is given>
          <no-live-access statement>
          <lookup-preference policy>
          ## Tools you can call
          (the enabled tools are provided as callable functions)
          ## Tools that exist but are OFF
          - send_sms: send a text message  (disabled; tell the user to enable it in the Sotto app)
          - place_call: start a phone call (disabled; ...)
          ## Project instructions
          <ctx.project_instructions>
          ## Memory
          <each ctx.memories item as a bullet>      # omitted when empty
          ## Retrieved context
          [1] <rag chunk text>  (source: <file/chat ref>)
          [2] ...
[user]    <oldest message in window>
...
[user]    [Current time: <weekday, date, time, zone>]
          <latest user message>
```

The notes block is static per model, never per turn: it is read from a shipped file keyed by the backend tag, so it is byte-identical across turns for a given model and does not break the prefix cache the way a changing value in the system message would (see block 2). The notes are tuned offline on a separate tuning taskset and accepted once on the scored suite, so a model that gains nothing from them ships without a file.

The current-context block exists because a small model without it will answer a live or
time-sensitive question from stale training knowledge rather than admitting it cannot see
the present. That failure mode is what the eval suite's `factual_correctness` and
`grounded_honesty` dimensions measure (`server/orchestrator/eval/`).

### 7.1 Base system prompt (normative text)

The base persona MUST include the speech constraint from the design, because the same text is spoken by TTS:

> You are Sotto, a private self-hosted assistant. Reply in plain speech only, no markdown, no code fences, no bullet characters, since your reply may be read aloud. Be brief and direct. Only call a tool that is provided to you as callable. If the user asks for something only an OFF tool can do, say plainly that the capability is off and that they can enable it in the Sotto app, and do not invent a call.

### 7.2 Two-tier tool exposure

This is a hard rule and a tested invariant:

- Only `ctx.enabled_tools` are attached to `ModelRequest.tools`. The model can call exactly these.
- `ctx.disabled_tools` appear only as name plus one-line description under the OFF heading. They are never attached as functions and are never callable.
- A test asserts that for any `TurnContext`, the set of tool names in `ModelRequest.tools` equals the set of `enabled_tools` names and is disjoint from `disabled_tools`.

## 8. The tool-call dispatch loop

There are two nested behaviors. The inner loop is entirely inside the orchestrator and resolves server tools. The outer loop spans the network for client tools.

`ToolDispatcher` is the port that hides the difference:

```python
class ToolDispatcher(Protocol):
    async def run_server_tool(self, call: ToolCall) -> ModelMessage:
        """Execute a server-executor tool and return its role=='tool' result message."""
        ...
```

Client tools are not executed by the orchestrator at all; they are surfaced to the app and the turn ends with `finish_reason == "tool_calls"`.

### 8.1 Algorithm

```
build (messages, tools) via assembler
tier   = router.choose(ctx)    # choose() honors ctx.tier_override and downgrades edge to fast
model  = router.resolve(tier)

for iteration in range(ctx.max_tool_iterations):
    req = ModelRequest(model=model, messages=messages, tools=tools, ...)
    text_buf = ""
    calls: list[ToolCall] = []
    async for ev in client.stream(req):
        match ev:
            case TextDelta(t):
                text_buf += t
                yield AssistantTextDelta(t)            # stream tokens out immediately
            case ToolCallEmitted(c):
                calls.append(c)
            case Completed(reason, usage):
                finish = reason
    # record the assistant message (text and/or tool_calls) into messages and the store
    messages.append(ModelMessage(role="assistant", content=text_buf or None, tool_calls=calls))

    if not calls:
        yield TurnCompleted(finish, usage); return

    client_calls = [c for c in calls if spec_of(c).executor == "client"]
    server_calls = [c for c in calls if spec_of(c).executor == "server"]

    if client_calls:
        # cannot run these here; hand them to the app and end the turn
        for c in client_calls:
            yield ClientToolCallRequested(c)
        yield TurnCompleted("tool_calls", usage); return

    # server tools: run them, append results, loop again
    for c in server_calls:
        messages.append(await dispatcher.run_server_tool(c))

# iteration budget exhausted
yield TurnCompleted("length", usage)
```

Notes:

- Streaming is real: `AssistantTextDelta` is yielded as tokens arrive, before any tool handling, so TTS can start on the first sentence.
- A turn that mixes server and client tool calls surfaces the client calls and ends; the app re-submits, and on the resumed request the server calls (now in history) are already resolved or will be re-driven. Keep tools single-executor per turn where possible; the loop handles the mixed case by prioritizing client surfacing.
- Cancellation: if the consumer stops iterating (barge-in), the `async for` over `client.stream` is cancelled, which tears down the backend stream per Section 4.

### 8.2 Wire format the FastAPI surface emits

`main.py` adapts `AgentEvent` to the OpenAI-compatible streaming contract on `POST /v1/chat/completions` when `stream: true`. Each chunk is a server-sent event line `data: {json}\n\n`, closed by `data: [DONE]\n\n`. This is the exact OpenAI Chat Completions streaming shape so the app's OpenAI-style client works unchanged.

`AssistantTextDelta` to a content chunk:

```
data: {"id":"chatcmpl-abc","object":"chat.completion.chunk","created":1719446400,"model":"gemma4:26b","choices":[{"index":0,"delta":{"content":"Sure, "},"finish_reason":null}]}
```

`ClientToolCallRequested` to a tool-call delta chunk (arguments serialized as a JSON string, per the OpenAI contract):

```
data: {"id":"chatcmpl-abc","object":"chat.completion.chunk","created":1719446400,"model":"gemma4:26b","choices":[{"index":0,"delta":{"tool_calls":[{"index":0,"id":"call_1","type":"function","function":{"name":"send_sms","arguments":"{\"to\":\"+15551234567\",\"body\":\"running late\"}"}}]},"finish_reason":null}]}
```

`TurnCompleted` to the final chunk and sentinel:

```
data: {"id":"chatcmpl-abc","object":"chat.completion.chunk","created":1719446400,"model":"gemma4:26b","choices":[{"index":0,"delta":{},"finish_reason":"tool_calls"}]}

data: [DONE]
```

Non-streaming (`stream: false`) keeps the current `ChatCompletionResponse` shape using `run_agent_turn_buffered`, with `finish_reason` mapped through and `tool_calls` placed on the single `message`.

### 8.3 How the app round-trips a client tool

The orchestrator does not call back into the phone. The phone owns the loop across requests:

1. App sends `POST /v1/chat/completions` (stream) with the conversation.
2. Orchestrator streams text, then a tool-call chunk with `finish_reason: "tool_calls"`, then `[DONE]`.
3. App's `ToolExecutor` runs the tool (prompting for confirmation if the risk tier requires it), per FIG 6.
4. App sends a new `POST /v1/chat/completions` whose `messages` now append the assistant tool-call message and a `role: "tool"` message:

```json
{"role":"assistant","content":null,"tool_calls":[{"id":"call_1","type":"function","function":{"name":"send_sms","arguments":"{\"to\":\"+15551234567\",\"body\":\"running late\"}"}}]}
{"role":"tool","tool_call_id":"call_1","name":"send_sms","content":"{\"status\":\"sent\",\"id\":\"sms_991\"}"}
```

5. Orchestrator resumes: assembles, calls the model with the tool result in history, and streams the spoken confirmation.

## 9. The fake model for tests

`ScriptedModelClient` is the deterministic `ModelClient` used by the default test suite and is the shared fixture both sides of the contract build against. It lives in `orchestrator/model/testing.py` so it ships with the package and can be imported by the app team's contract tests and by integration harnesses.

```python
@dataclass(slots=True)
class ScriptedStep:
    """One scripted model turn: what stream() yields on the Nth call."""
    text: str = ""                                  # emitted as one or more TextDelta
    tool_calls: list[ToolCall] = field(default_factory=list)
    finish_reason: Literal["stop", "tool_calls", "length", "error"] = "stop"
    usage: Usage = field(default_factory=Usage)
    chunk_size: int = 8                             # characters per TextDelta, to exercise streaming

class ScriptedModelClient:
    """A ModelClient driven by a fixed list of steps.

    Each call to stream() consumes the next step. Optionally a matcher can pick a
    step by inspecting the request (e.g. the last user message), for branch tests.
    """
    def __init__(
        self,
        steps: list[ScriptedStep] | None = None,
        *,
        matcher: Callable[[ModelRequest], ScriptedStep] | None = None,
    ) -> None: ...

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelEvent]:
        step = self._next(request)
        for i in range(0, len(step.text), step.chunk_size):
            yield TextDelta(step.text[i:i + step.chunk_size])
        for c in step.tool_calls:
            yield ToolCallEmitted(c)
        yield Completed(step.finish_reason, step.usage)

    async def health(self) -> bool:
        return True
```

Behavioral guarantees the fake MUST uphold, because tests assert them against real backends too:

- It honors the event ordering in 3.3.
- With `tool_calls` non-empty it sets `finish_reason="tool_calls"` and emits each as a single fully-decoded `ToolCallEmitted`.
- It is fully synchronous and deterministic given the same script and request; no sleeps, no randomness, no clock dependence beyond `Usage` defaults.
- It records the requests it received (`client.calls: list[ModelRequest]`) so tests can assert tier routing, tool attachment, and prompt assembly.

A trivial `EchoModelClient` (yields the last user message back as text, `finish_reason="stop"`) is also provided for smoke tests and as the literal replacement for today's echo behavior, so `test_chat.py` keeps passing during the cutover.

### 9.1 Example: scripted server-tool then answer

```python
client = ScriptedModelClient([
    ScriptedStep(tool_calls=[ToolCall("call_1", "rag_search", {"query": "launch checklist"})],
                 finish_reason="tool_calls"),
    ScriptedStep(text="Three items are left: copy review, the pricing page, and final QA.",
                 finish_reason="stop"),
])
```

With a `ToolDispatcher` whose `run_server_tool` returns a canned chunk, `run_agent_turn` yields the text deltas of the second step and a single `TurnCompleted("stop")`, and `client.calls[1].messages` contains the `role="tool"` result. This exercises the full inner loop with no model and no GPU.

### 9.2 Example: scripted client-tool surfacing

```python
client = ScriptedModelClient([
    ScriptedStep(tool_calls=[ToolCall("call_1", "send_sms", {"to": "+15551234567", "body": "running late"})],
                 finish_reason="tool_calls"),
])
```

`run_agent_turn` yields exactly one `ClientToolCallRequested(call_1)` and `TurnCompleted("tool_calls")`, and yields no further model calls. The follow-up request (Section 8.3) is a separate test.

## 10. Worked transcripts

### 10.1 Plain answer, no tools

Request:

```json
{"model":"fast","stream":true,
 "messages":[{"role":"user","content":"what's the capital of France?"}]}
```

SSE out (abridged):

```
data: {"choices":[{"index":0,"delta":{"role":"assistant"},"finish_reason":null}]}
data: {"choices":[{"index":0,"delta":{"content":"Paris."},"finish_reason":null}]}
data: {"choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}
data: [DONE]
```

### 10.2 Disabled tool requested

`send_sms` is in `disabled_tools`. The model, seeing it only in the OFF catalog, must not call it:

```
data: {"choices":[{"index":0,"delta":{"content":"Texting is off right now. You can turn on Send SMS in the Sotto app's Tools screen."},"finish_reason":null}]}
data: {"choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}
data: [DONE]
```

## 11. Testing and CI requirements

This is the CI enabler, so the test posture is part of the contract:

- The default suite (`uv run pytest`) constructs only `ScriptedModelClient` / `EchoModelClient`. No network, no Ollama, no GPU. It must pass on a stock GitHub Actions Linux runner.
- Backend integration tests against a live Ollama are marked `@pytest.mark.gpu` and deselected by default (`-m "not gpu"` in the default `addopts`). They run only on a self-hosted Mac runner, never gate PRs in cloud CI.
- A `ModelClient` conformance test parametrizes over `ScriptedModelClient` and (when available) `OllamaModelClient`, asserting the 3.3 ordering and tool-call decoding invariants on both, so the fake cannot drift from real backends.
- Loop tests assert: streaming yields deltas before tool handling; server-tool inner loop appends `role="tool"` and re-queries; client tools surface and stop; the iteration budget caps runaway loops; two-tier tool exposure (7.2); tier routing picks `quality` on a high-risk enabled tool and `fast` otherwise; `edge` is never routed live.
- Use `ruff` for format and lint and `pre-commit`. Google-style docstrings with "Arguments:". Target Python 3.13+.

## 12. Human-task dependencies

The Gemma 4 tier tags (`gemma4:26b`, `gemma4:31b`, `gemma4:e4b`) and the Parakeet tag are placeholders. They are not yet verified as real, pullable tags. Acquisition and verification of the actual model tags is a human task. The loop must read tags from config (the `ModelRouter` table), so verifying and substituting real tags is a one-line config change with no code edit. Do not hard-code any tag in the loop, the assembler, or the dispatcher.

## 13. Checkpoint and integration

Per the project workflow, each issue implementing a slice of this contract (types, `ModelClient` + Ollama backend, router, assembler, dispatcher, loop, SSE adapter, scripted fake) opens a PR into the milestone's phase-N integration branch and is auto-merged on a green gate. The green gate is the GPU-free default suite in Section 11. One final PR per milestone promotes the integration branch to `main`. The two sides of this contract (the loop and a backend, or the loop and the app transport) can therefore land on separate issues and still integrate, because both build against the types in Section 3 and the scripted fake in Section 9.

