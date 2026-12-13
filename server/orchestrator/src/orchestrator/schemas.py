# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Pydantic schemas for the OpenAI-compatible chat completions surface.

These models cover the subset of the OpenAI chat completions API that the
orchestrator currently supports. They are intentionally permissive so that
clients built against the OpenAI SDK can talk to this service unchanged.
"""

from __future__ import annotations

import time
import uuid
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    StringConstraints,
    field_validator,
    model_serializer,
    model_validator,
)

# The one ``model`` value a chat completion request may send. The orchestrator
# serves a single selected model, so clients name the service rather than a tag;
# the response reports the backend tag that actually produced the reply.
SERVED_MODEL_ALIAS: str = "sotto"


class ChatMessage(BaseModel):
    """A single message in a chat completion request or response.

    Arguments:
        role: The author role, for example "user", "assistant", or "system".
        content: The textual content of the message.
    """

    role: str
    content: str


class StreamOptions(BaseModel):
    """Options that tune a streamed response.

    Arguments:
        include_usage: When true, the stream emits one usage-only chunk after the
            terminal chunk and before the ``[DONE]`` sentinel (api.md section 8.5).
    """

    include_usage: bool = False


class ChatCompletionRequest(BaseModel):
    """Request body for POST /v1/chat/completions.

    Unknown fields are ignored, not rejected (``extra="ignore"``), so a stock
    OpenAI SDK client may send fields this server does not implement (for example
    ``seed``, ``presence_penalty``, ``tools``) and still get a 200 (api.md
    section 5.1).

    Arguments:
        model: Must be ``"sotto"`` (:data:`SERVED_MODEL_ALIAS`); the server serves
            its one selected model and reports that model's tag in the response.
        messages: The conversation history to complete.
        stream: When true, the response is a Server-Sent Events stream of
            ``chat.completion.chunk`` events (api.md section 8); otherwise the
            aggregated JSON response is returned.
        stream_options: Streaming knobs, honored only when ``stream`` is true.
        temperature: Sampling temperature forwarded to the backend, or None.
        top_p: Nucleus-sampling probability mass forwarded to the backend, or None.
        max_tokens: Upper bound on generated tokens, or None for the backend default.
        stop: Up to four stop sequences, a single string or a list, or None.
        project_id: sotto routing extension: the owning project (api.md section 7).
        chat_id: sotto routing extension: the target chat (api.md section 7).
        store: When false the turn is not recorded: no chat is created and no
            messages are persisted (api.md section 7.5). None (absent, or an
            explicit null, which OpenAI types as legal) means unset, which is the
            stateful behavior every sotto client wants.
    """

    model_config = ConfigDict(extra="ignore")

    model: str
    messages: list[ChatMessage]
    stream: bool = False
    stream_options: StreamOptions | None = None
    temperature: float | None = None
    top_p: float | None = None
    max_tokens: int | None = None
    stop: str | list[str] | None = None
    project_id: str | None = None
    chat_id: str | None = None
    store: bool | None = None


class ChatCompletionChoice(BaseModel):
    """One completion choice in a response.

    Arguments:
        index: Position of this choice in the choices list.
        message: The generated message.
        finish_reason: Why generation stopped, for example "stop".
    """

    index: int
    message: ChatMessage
    finish_reason: str = "stop"


class Usage(BaseModel):
    """Token accounting for a completion.

    Arguments:
        prompt_tokens: Tokens consumed by the prompt.
        completion_tokens: Tokens produced in the completion.
        total_tokens: Sum of prompt and completion tokens.
    """

    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


class ChatCompletionResponse(BaseModel):
    """Response body for POST /v1/chat/completions.

    Arguments:
        id: Unique identifier for this completion.
        object: Object type discriminator, always "chat.completion".
        created: Unix timestamp (seconds) when the completion was created.
        model: The backend tag of the selected model that produced the completion.
        choices: The generated choices.
        usage: Token accounting for the completion.
        project_id: sotto routing extension: the resolved owning project (api.md 7).
        chat_id: sotto routing extension: the resolved target chat (api.md 7), or
            None for a ``store: false`` turn that resolved no chat (api.md 7.5).
        sotto_activity: sotto extension: the turn's activity items, the ``served``
            item last. Omitted from the JSON (not null) when the turn had none.
    """

    id: str = Field(default_factory=lambda: f"chatcmpl-{uuid.uuid4().hex}")
    object: str = "chat.completion"
    created: int = Field(default_factory=lambda: int(time.time()))
    model: str
    choices: list[ChatCompletionChoice]
    usage: Usage = Field(default_factory=Usage)
    project_id: str
    chat_id: str | None
    sotto_activity: list[ActivityItemOut] | None = None

    @model_serializer(mode="wrap")
    def _omit_empty_activity(self, handler: SerializerFunctionWrapHandler) -> dict[str, object]:
        """Drop ``sotto_activity`` from the output when there is none."""
        data: dict[str, object] = handler(self)
        if data.get("sotto_activity") is None:
            data.pop("sotto_activity", None)
        return data


# --- Projects / chats / messages REST surface (data-and-rest.md sections 3-4) ---


def _trim(value: str | None) -> str | None:
    """Strip surrounding whitespace from an optional string field.

    Arguments:
        value: The raw field value, or None.

    Returns:
        The trimmed string, or None when the input was None.
    """
    return value.strip() if value is not None else None


class ProjectCreate(BaseModel):
    """Request body for POST /v1/projects (data-and-rest.md section 4.1).

    Unknown fields are rejected (``extra="forbid"``) so a typo in a write payload
    surfaces as a 422 rather than being silently dropped (data-and-rest.md 2.3).

    Arguments:
        name: Human-readable project name, 1..200 chars after trim.
        instructions: Optional project-level system instructions.
        tool_overrides: Optional per-project tool overrides, by tool id. Written as
            project-scope ``tool_policy`` rows; a phone tool may only be set false.
        memory_overrides: Optional per-project memory sharing controls (memory.md
            section 5). Semantic validation (known knobs, value ranges) happens at
            the store boundary and surfaces as a 422.
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    instructions: str | None = None
    tool_overrides: dict[str, bool] | None = None
    memory_overrides: dict[str, object] | None = None

    @field_validator("name", "instructions", mode="before")
    @classmethod
    def _strip(cls, value: str | None) -> str | None:
        """Trim surrounding whitespace before length validation."""
        return _trim(value)


class ProjectUpdate(BaseModel):
    """Request body for PATCH /v1/projects/{project_id} (data-and-rest.md 4.11).

    A partial update: only the keys present in the body change. Presence is read
    from ``model_fields_set`` rather than from a None default, so an explicit
    ``"instructions": null`` clears the instructions while omitting the key leaves
    them alone. ``id`` and ``created_at`` are immutable.

    ``name`` is the one field that is never nullable: a project always has a name,
    so an explicit null is a 422 rather than a clear.

    Arguments:
        name: New project name, 1..200 chars after trim.
        instructions: New instructions, or null to clear them.
        tool_overrides: The replacement override map (a replacement, not a merge),
            or null to clear every override. Rows for tools missing from it are
            deleted; a phone tool may only be set false.
        memory_overrides: The replacement memory controls (memory.md section 5), or
            null to inherit every deployment knob again.
    """

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=200)
    instructions: str | None = None
    tool_overrides: dict[str, bool] | None = None
    memory_overrides: dict[str, object] | None = None

    @field_validator("name", "instructions", mode="before")
    @classmethod
    def _strip(cls, value: str | None) -> str | None:
        """Trim surrounding whitespace before length validation."""
        return _trim(value)

    @model_validator(mode="after")
    def _reject_null_name(self) -> ProjectUpdate:
        """Reject an explicit null name, which the optional type would let through.

        Returns:
            This model, unchanged, when the body is valid.

        Raises:
            ValueError: When ``name`` was sent explicitly as null.
        """
        if "name" in self.model_fields_set and self.name is None:
            raise ValueError("name may not be null")
        return self


class ChatCreate(BaseModel):
    """Request body for POST /v1/chats (data-and-rest.md section 4.4).

    Arguments:
        project_id: Owning project, or None/absent for a project-less chat.
        title: Optional chat title, 0..200 chars after trim.
    """

    model_config = ConfigDict(extra="forbid")

    project_id: str | None = None
    title: str | None = Field(default=None, max_length=200)

    @field_validator("title", mode="before")
    @classmethod
    def _strip(cls, value: str | None) -> str | None:
        """Trim surrounding whitespace before length validation."""
        return _trim(value)


class ChatUpdate(BaseModel):
    """Request body for PATCH /v1/chats/{chat_id} (data-and-rest.md section 4.8).

    A partial update keyed on presence, like :class:`ProjectUpdate`: only the keys
    present in the body change, read from ``model_fields_set``. The one exception
    is an empty body ``{}``, which still clears the title as it always has, so a
    client that clears a title by omitting it keeps working.

    Arguments:
        title: The new title, 0..200 chars after trim, or null to clear it.
        pinned: Whether the chat is pinned.
        hidden: Only ``false``: promotes a hidden voice chat into the chat list
            ("Keep"). A client can never hide a chat.
        shared: Whether the chat feeds its project's notes. Only a chat in a
            project other than the default one can be shared.
        project_id: The project to move the chat to. The default project's id, or
            null, moves the chat out of its project (into the default project).
    """

    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, max_length=200)
    pinned: bool | None = None
    hidden: Literal[False] | None = None
    shared: bool | None = None
    project_id: str | None = None

    @field_validator("title", mode="before")
    @classmethod
    def _strip(cls, value: str | None) -> str | None:
        """Trim surrounding whitespace before length validation."""
        return _trim(value)

    @field_validator("pinned", "hidden", "shared")
    @classmethod
    def _reject_null_flag(cls, value: bool | None) -> bool | None:
        """Reject an explicit null flag; an omitted flag is never validated.

        Raises:
            ValueError: When the flag was sent as null.
        """
        if value is None:
            raise ValueError("a flag may be true or false, not null")
        return value


class NoteUpdate(BaseModel):
    """Request body for PATCH /v1/notes/{note_id} (data-and-rest.md section 4.14).

    A note is one line: runs of whitespace, newlines included, collapse to one
    space, and the ends are trimmed before the length check.

    Arguments:
        content: The note's new text, 1..500 chars.
    """

    model_config = ConfigDict(extra="forbid")

    content: str = Field(min_length=1, max_length=500)

    @field_validator("content", mode="before")
    @classmethod
    def _one_line(cls, value: object) -> object:
        """Collapse whitespace runs to single spaces and trim the ends."""
        return " ".join(value.split()) if isinstance(value, str) else value


class ToolPolicySet(BaseModel):
    """Request body for PUT /v1/tools/policy, one tool switch (tools.md section 4.4).

    The mac-app and scripts set toggles here; the phone sends ``tool_toggle`` changes
    on ``sotto/sync/1`` (sync.md section 7.4). With phone sync configured, a global
    or project write is published through the same change log, so both reconcile
    last-write-wins on ``updated_at`` in one place.

    Arguments:
        tool_name: The tool's stable registry ``name`` (tools.md 1.1). Rejected with
            a 422 when it is not a registered tool.
        scope: The policy scope, ``global`` (default), ``project``, or ``chat``.
        scope_id: The project or chat id the scope applies to; must be null for
            ``global`` and set otherwise.
        enabled: Whether this scope enables the tool.
        confirm: A per-scope confirmation override (``always`` or ``never``), or None
            to keep the current one (the tier default when there is none).
        updated_at: The edit's Unix-seconds timestamp, the last-write-wins key. None
            lets the Mac stamp it at receipt, so the edit wins.
    """

    model_config = ConfigDict(extra="forbid")

    tool_name: str = Field(min_length=1, max_length=64)
    scope: Literal["global", "project", "chat"] = "global"
    scope_id: str | None = None
    enabled: bool
    confirm: Literal["always", "never"] | None = None
    updated_at: float | None = None


class ToolPolicyOut(BaseModel):
    """Response body for the tool-policy write-through (the stored row, tools.md 4.2).

    Arguments:
        tool_name: The tool's registry ``name``.
        scope: The stored scope.
        scope_id: The scope's target id, or None for ``global``.
        enabled: Whether the tool is enabled at this scope.
        confirm: The per-scope confirmation override, or None.
        updated_at: The stored last-write-wins timestamp.
    """

    tool_name: str
    scope: str
    scope_id: str | None
    enabled: bool
    confirm: str | None
    updated_at: float


class ToolPolicyRowOut(BaseModel):
    """The policy row stored at one scope, as the policy read reports it.

    Arguments:
        enabled: Whether this scope enables the tool.
        confirm: The per-scope confirmation override, or None.
    """

    enabled: bool
    confirm: str | None


class EffectiveToolPolicyEntry(BaseModel):
    """One tool's stored row and effective enablement at a scope (tools.md 4.4).

    Arguments:
        name: The tool's registry ``name``.
        executor: ``phone`` or ``mac``.
        row: The row stored at exactly the requested scope, or null when the scope
            states nothing for the tool.
        effective: Whether a turn at this scope would be able to call the tool,
            after inheritance, the phone-tool rule, and ``web_search`` being
            withheld when no search backend is configured.
    """

    name: str
    executor: str
    row: ToolPolicyRowOut | None
    effective: bool


class EffectiveToolPolicy(BaseModel):
    """Response body for GET /v1/tools/policy (tools.md section 4.4).

    Arguments:
        tools: One entry per live registry tool, in registry order.
    """

    tools: list[EffectiveToolPolicyEntry]


class ToolCatalogEntry(BaseModel):
    """One registry tool as the catalog read exposes it (tools.md section 4.5).

    The descriptor's ``parameters`` JSON Schema is deliberately absent: it exists so
    the model can call the tool, and a settings surface listing tools to toggle has
    no use for it.

    Arguments:
        name: The stable snake_case machine id, the key an override map uses.
        display_name: The human label for a toggle row.
        description: The one-line blurb, shown under the label.
        risk: The risk tier, one of ``low``, ``medium``, ``high`` (section 5).
        executor: ``phone`` for a device round trip, ``mac`` for an in-process tool.
        backed_by: The OS permission, Shizuku capability, or ``server``.
        capability: The capability key the phone reports as granted, or null for a
            Mac-side tool.
        unavailable_reason: Null when this Mac can run the tool; otherwise a short
            machine code (``no_search_backend``). Clients treat an unknown code as
            a generic "unavailable". It is a fact about this Mac's configuration, not
            about enablement.
    """

    name: str
    display_name: str
    description: str
    risk: str
    executor: str
    backed_by: str
    capability: str | None
    unavailable_reason: str | None = None


class ToolCatalog(BaseModel):
    """Response body for GET /v1/tools (tools.md section 4.5).

    Arguments:
        tools: Every registered tool, in registry order.
    """

    tools: list[ToolCatalogEntry]


class AuditStatusOut(BaseModel):
    """Response body for GET /v1/audit/status (tools.md section 7.4).

    Surfaces the deployment's retention and privacy posture so the app can show
    it, in particular the active argument-content-recording (PII) state that debug
    mode is not allowed to keep silent.

    Arguments:
        retention: The retention mode, one of ``off``, ``window``, or
            ``indefinite``.
        window_seconds: The retention window in seconds when ``retention`` is
            ``window``, else null.
        debug: Whether audit debug mode is configured on.
        recording_argument_content: Whether argument values (potential PII) are
            actually being persisted right now (debug on over a recording trail).
    """

    retention: Literal["off", "window", "indefinite"]
    window_seconds: float | None
    debug: bool
    recording_argument_content: bool


class AuditInvocationOut(BaseModel):
    """One exported tool-invocation record (tools.md section 7.1).

    Arguments:
        id: Record id.
        chat_id: Owning chat, or null.
        turn_id: Owning agent turn, or null.
        invocation_id: The model ``tool_calls[].id``, or null.
        tool_name: Registry name of the invoked tool.
        risk: Resolved risk tier, or ``unknown``.
        executor: ``phone``, ``mac``, or ``unknown``.
        arguments: Validated argument values, or null in the metadata-only posture.
        requires_confirmation: Whether the call required confirmation.
        decision: ``approved``/``denied``, or null when none was required.
        status: Terminal result status.
        error_code: Error code on a non-ok status, or null.
        peer_id: Verified iroh peer, or null.
        reused: True when the result was reused from an earlier run of the same
            turn and the tool was not dispatched again.
        source: ``mac`` for a call the orchestrator dispatched, ``phone`` for one the
            phone ran itself and reported (``POST /v1/local-turns``).
        created_at: Unix seconds when recorded.
    """

    id: str
    chat_id: str | None
    turn_id: str | None
    invocation_id: str | None
    tool_name: str
    risk: str
    executor: str
    arguments: dict[str, object] | None
    requires_confirmation: bool
    decision: str | None
    status: str
    error_code: str | None
    peer_id: str | None
    reused: bool = False
    source: str = "mac"
    created_at: float


class AuditGrantOut(BaseModel):
    """One exported permission-grant snapshot (tools.md section 7.2).

    Arguments:
        id: Record id.
        peer_id: Reporting iroh peer, or null.
        granted: Capability keys reported as granted at that moment.
        shizuku: Whether the Shizuku bridge was authorized at report time.
        created_at: Unix seconds when recorded.
    """

    id: str
    peer_id: str | None
    granted: list[str]
    shizuku: bool
    created_at: float


class AuditExportOut(BaseModel):
    """Response body for GET /v1/audit/export (tools.md section 7.4).

    A complete local dump of both record kinds, each newest first, so the owner can
    keep a copy before clearing the trail.

    Arguments:
        invocations: Every tool-invocation record.
        grants: Every permission-grant snapshot.
    """

    invocations: list[AuditInvocationOut]
    grants: list[AuditGrantOut]


class AuditClearOut(BaseModel):
    """Response body for POST /v1/audit/clear (tools.md section 7.4).

    Arguments:
        cleared: The total number of records deleted by the all-or-nothing clear.
    """

    cleared: int


class ProjectOut(BaseModel):
    """Response body for a project (data-and-rest.md section 3.1).

    Arguments:
        id: Server-generated uuid.
        name: Human-readable project name.
        instructions: Project-level system instructions, or null.
        tool_overrides: Per-project tool overrides, by tool id, derived from the
            project's ``scope='project'`` ``tool_policy`` rows.
        memory_overrides: Per-project memory sharing controls, holding only the
            knobs the project has set (memory.md section 5).
        created_at: Unix timestamp (seconds) when the project was created.
        is_default: Whether this is the implicit default project. Its chats are
            "not in a project", and the apps never show it as a project.
    """

    id: str
    name: str
    instructions: str | None
    tool_overrides: dict[str, bool]
    memory_overrides: dict[str, object]
    created_at: float
    is_default: bool


class ChatOut(BaseModel):
    """Response body for a chat's metadata (data-and-rest.md section 3.2).

    The chat object never embeds its messages; those are fetched through the
    messages endpoint so chat list and get stay bounded in size.

    Arguments:
        id: Server-generated uuid.
        project_id: Owning project, or null for a project-less chat.
        title: Chat title, or null.
        created_at: Unix timestamp (seconds) when the chat was created.
        origin: Where the chat started: ``app``, or ``wake`` for the "Hey sotto"
            overlay.
        hidden: Whether the chat is a hidden voice chat, kept out of the chat list.
        pinned: Whether the owner pinned the chat.
        shared: Whether the chat feeds its project's notes.
        last_activity_at: Unix timestamp of the chat's newest turn, or its
            ``created_at`` before the first one. Chat lists sort on it.
        user_turns: How many user turns the chat has recorded.
    """

    id: str
    project_id: str | None
    title: str | None
    created_at: float
    origin: str
    hidden: bool
    pinned: bool
    shared: bool
    last_activity_at: float
    user_turns: int


class NoteOut(BaseModel):
    """Response body for one project note (data-and-rest.md section 3.5).

    Arguments:
        id: Server-generated uuid.
        project_id: The project the note belongs to.
        chat_id: The chat the note came from, or null.
        chat_title: That chat's title, or null when it has none or there is no chat.
        content: The note text.
        created_at: Unix timestamp (seconds) when the note was written.
        updated_at: Unix timestamp (seconds) of the note's last change.
        owner_edited: Whether the owner edited the note. Extraction never rewrites
            such a note.
    """

    id: str
    project_id: str
    chat_id: str | None
    chat_title: str | None
    content: str
    created_at: float
    updated_at: float
    owner_edited: bool


class NotesOut(BaseModel):
    """Response body for GET /v1/projects/{project_id}/notes (section 4.13).

    Arguments:
        notes: The project's live notes, oldest first. A client groups them by
            ``chat_id``.
        tokens_used: The estimated size of the notes block every chat in the
            project carries.
        token_cap: The size the block is held under.
    """

    notes: list[NoteOut]
    tokens_used: int
    token_cap: int


class ActivityItemOut(BaseModel):
    """One item of a turn's activity list (data-and-rest.md section 3.3).

    Arguments:
        id: The item id, stable within the turn (``tool_0_1``, ``ctx_notes``).
        kind: ``tool``, ``context``, ``thinking`` or ``served``.
        state: ``running``, ``done``, ``failed`` or ``skipped``.
        label: The plain-text title, at most 80 characters.
        tool: The tool name for a tool item, else null.
        started_at: Unix seconds the item began, or null.
        ended_at: Unix seconds the item settled, or null.
        summary: A one-line outcome, at most 80 characters, or null.
        detail: A longer plain-text body, at most 4000 characters, or null.
    """

    id: str
    kind: str
    state: str
    label: str
    tool: str | None = None
    started_at: float | None = None
    ended_at: float | None = None
    summary: str | None = None
    detail: str | None = None


class MessageOut(BaseModel):
    """Response body for a message (data-and-rest.md section 3.3).

    Arguments:
        id: Server-generated uuid.
        chat_id: The owning chat.
        role: One of system, user, assistant, tool.
        content: The textual content; may be empty, never null.
        created_at: Unix timestamp (seconds) when the message was recorded.
        activity: The turn's activity items on an assistant reply, else null (a
            user message, or a reply stored before the list existed).
    """

    id: str
    chat_id: str
    role: str
    content: str
    created_at: float
    activity: list[ActivityItemOut] | None = None


# --- Memory management surface (memory.md section 7) -----------------------


class MemoryCreate(BaseModel):
    """Request body for POST /v1/memories (memory.md section 7).

    Unknown fields are rejected (``extra="forbid"``) so a typo in a write payload
    surfaces as a 422 rather than being silently dropped. Content bounds and the
    scope/project coupling are enforced at the store boundary so their stable
    error codes (``content_empty``, ``content_too_long``, ``scope_project_coupled``)
    reach the client, so they are deliberately not re-checked here.

    Arguments:
        content: The memory text, plain prose. Bounds validated at the store.
        scope: The retrieval boundary, global or project.
        project_id: Owning project when scope is project, else None/absent.
        source: How the memory was created; defaults to an explicit user entry.
        embedding: Never accepted from a client; the server embeds. Present only so
            a client that sends it gets the documented ``embedding_not_accepted``
            422 rather than a generic schema error.
    """

    model_config = ConfigDict(extra="forbid")

    content: str
    scope: Literal["global", "project"]
    project_id: str | None = None
    source: Literal["user", "assistant", "import"] = "user"
    embedding: object | None = None


class MemoryUpdate(BaseModel):
    """Request body for PATCH /v1/memories/{id} (memory.md section 7).

    Every field is optional; only the fields present change. Editing ``content``
    re-embeds server-side (memory.md section 1.1). Because scope and project_id are
    coupled, a client moving a memory between scopes sends both together.

    Arguments:
        content: New content, or None to leave unchanged.
        scope: New scope, or None to leave unchanged.
        project_id: New project id, or None to leave unchanged.
        pinned: New pinned flag, or None to leave unchanged.
        embedding: Never accepted from a client; see :class:`MemoryCreate`.
    """

    model_config = ConfigDict(extra="forbid")

    content: str | None = None
    scope: Literal["global", "project"] | None = None
    project_id: str | None = None
    pinned: bool | None = None
    embedding: object | None = None


class MemoryOut(BaseModel):
    """Response body for a memory (memory.md section 1.3).

    The ``embedding`` vector is intentionally absent: it lives server-side only and
    never crosses the wire. A client that needs to know whether a re-embed is
    pending reads ``embedding_model``.

    Arguments:
        id: Stable UUIDv4 primary key.
        scope: The retrieval boundary, global or project.
        project_id: Owning project when scope is project, else null.
        content: The memory text.
        source: How the memory was created.
        embedding_model: Model id and revision behind the vector, or empty when the
            vector is missing or stale and awaits a re-embed.
        created_at: Unix seconds when the row was inserted.
        updated_at: Unix seconds, bumped on any content or scope edit.
        last_used_at: Unix seconds when last injected into a prompt, or null.
        use_count: Times injected into a prompt.
        pinned: When true, never auto-expired by retention.
    """

    id: str
    scope: Literal["global", "project"]
    project_id: str | None
    content: str
    source: Literal["user", "assistant", "import"]
    embedding_model: str
    created_at: float
    updated_at: float
    last_used_at: float | None
    use_count: int
    pinned: bool


class MemoryList(BaseModel):
    """Response body for GET /v1/memories (memory.md section 7).

    A management listing is a flat ``{"data": [...]}`` envelope, not the cursor
    page the chat surface uses: the corpus is user-sized and bounded by the
    per-scope retention cap, so it is returned whole.

    Arguments:
        data: The matching live memories, unranked.
    """

    data: list[MemoryOut]


class ModelEvaluation(BaseModel):
    """How an installed model compares with the recommended one (#418).

    Arguments:
        verdict: One of the six verdict codes (``recommended``, ``comparable``,
            ``above``, ``weaker``, ``not_fit_safety``, ``not_fit_latency``). A
            plain string here so this module does not import the eval package.
        summary: The sentence to show for the verdict, built on the server.
    """

    verdict: str
    summary: str


class ModelInfo(BaseModel):
    """One installed model on the mini (issue #226, ``GET /v1/models``).

    Arguments:
        name: The backend tag, for example ``gemma4:26b``.
        size: On-disk size in bytes, or null when the backend omits it.
        modified_at: Last-modified timestamp string from the backend, or null.
        evaluation: The model's verdict, or null when it has not been evaluated.
    """

    name: str
    size: int | None = None
    modified_at: str | None = None
    evaluation: ModelEvaluation | None = None


class LoadedModel(BaseModel):
    """One resident model on the mini (issue #226, the ``loaded`` list).

    Arguments:
        name: The backend tag currently loaded in memory.
        size_vram: Bytes resident, or null when the backend omits it.
        expires_at: When the model unloads (Ollama's ``UNTIL``); a pinned model
            reports a far-future value, or null when the backend omits it.
    """

    name: str
    size_vram: int | None = None
    expires_at: str | None = None


class ModelsList(BaseModel):
    """Response body for ``GET /v1/models`` (issue #226, #418).

    The sotto model-management shape, distinct from OpenAI's ``{"object": "list",
    "data": [...]}``: it carries which models are installed (each with its
    verdict), which single model sotto is using, which one is recommended, and
    which are resident.

    Arguments:
        models: Every installed model.
        active: The model every turn runs on, whether or not it is installed.
        recommended: The recommended model's tag.
        evaluations_url: Where the full model comparison is published.
        loaded: The currently resident models.
    """

    models: list[ModelInfo]
    active: str
    recommended: str
    evaluations_url: str
    loaded: list[LoadedModel]


class ActiveModelRequest(BaseModel):
    """Request body for ``POST /v1/models/active`` (issue #226, #418).

    Arguments:
        model: The backend tag to use. Required, and not blank.
    """

    model: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class ActiveModelResponse(BaseModel):
    """Response body for ``POST /v1/models/active`` (issue #226, #418).

    Arguments:
        active: The model now in use.
    """

    active: str


class ModelPullRequest(BaseModel):
    """Request body for ``POST /v1/models/pull`` (issue #226).

    Arguments:
        model: The backend tag to download.
    """

    model: str = Field(min_length=1)


class Page[ItemT](BaseModel):
    """A page of list results with an opaque cursor (data-and-rest.md 3.4).

    Arguments:
        items: The resource objects on this page, in the endpoint's ordering.
        next_cursor: Opaque cursor for the next page, or null when exhausted.
    """

    items: list[ItemT]
    next_cursor: str | None = None


ChatCompletionResponse.model_rebuild()
