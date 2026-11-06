# Sotto global-memory contract

> Status: living contract. This document is authoritative for the global-memory feature (Phase 6) and is specified now, ahead of implementation, so the two sides of the contract (the Python orchestrator store/retrieval on the Mac, and the management surface the phone and mac-app drive over the iroh link) do not diverge. When this file and `docs/index.html` disagree, the design page is the intent and this file should be corrected. Edit this file in the same PR as any change to memory behavior.

## 0. Scope of this contract

This spec covers the durable, cross-chat "global memory" layer: scope 3 in the three-scopes model (`docs/index.html`, section 13). It does not redefine chat history (scope 1) or project instructions and files (scope 2), though it shares the same database and the same `ChatStore`-style interface conventions.

Two independent implementers must be able to build compatible code from this document:

- Side A (server): the orchestrator's `MemoryStore` implementation, embedding, retrieval, and retention, behind the same interface pattern as `server/orchestrator/src/orchestrator/store.py`. There are two concrete impls (SQLite + `sqlite-vec`, Postgres + `pgvector`) and one shared contract test that both must pass.
- Side B (clients): the phone (Kotlin) and mac-app (Swift), which call the management endpoints to view, edit, delete, and scope memories, and which mirror memory rows for offline reading.

Project notes (the short notes a shared chat writes into its project) are not memories. They have their own table, lifecycle, and rules, set out in section 11.

Everything in this contract runs on the Mac. Clients reach it over the iroh peer-to-peer link through the orchestrator's HTTP surface. Authentication is the iroh peer public-key allowlist on the Mac (the same app-layer identity used everywhere in Sotto). There are no bearer tokens and no public surface. A request that arrives over an allowlisted peer connection is authorized; a request from any other peer never reaches the orchestrator.

## 1. Data model

### 1.1 The memory record

A memory is one durable fact, preference, or instruction the assistant may recall in a later, unrelated chat. The canonical fields:

| Field | Type | Notes |
| --- | --- | --- |
| `id` | string (UUIDv4) | Stable primary key. Client-visible. |
| `scope` | enum `global` \| `project` | See section 2. Hard retrieval boundary. |
| `project_id` | string \| null | Required when `scope = project`, must be null when `scope = global`. Foreign key to `projects.id`. |
| `content` | string (text) | The memory itself, plain prose, no markdown. 1 to 2000 chars. This is what gets embedded and what is injected into the prompt. |
| `source` | enum `user` \| `assistant` \| `import` | How the memory was created. `user`: explicit user entry or edit. `assistant`: model proposed and was confirmed. `import`: bulk/migration. |
| `embedding` | float32[768] | Vector of `content`. Computed server-side only. Never sent by clients. See section 4. |
| `embedding_model` | string | The model id and revision that produced `embedding`, e.g. `embeddinggemma:300m@1`. Lets a model change trigger a re-embed rather than silently mixing vector spaces. |
| `created_at` | float (unix seconds) | Set on insert. |
| `updated_at` | float (unix seconds) | Bumped on any content or scope edit. Used for last-write-wins sync. |
| `last_used_at` | float (unix seconds) \| null | Set when this memory is actually injected into a prompt. Drives retention. |
| `use_count` | int | Incremented on each injection. Drives retention and ranking ties. |
| `pinned` | bool | If true, never auto-expired by retention (section 3). Default false. |

Rules:

- `content` is the only embedded text. Editing `content` MUST re-embed and update `embedding_model`, `embedding`, and `updated_at` atomically in the same transaction.
- `scope` and `project_id` are coupled. A row with `scope = global AND project_id IS NOT NULL`, or `scope = project AND project_id IS NULL`, is invalid and MUST be rejected at the store boundary (and enforced by a DB CHECK constraint).
- Clients never compute or send embeddings. They send `content`, `scope`, and `project_id`; the server embeds.

### 1.2 Python schema (server side)

Mirror the existing `store.py` dataclass style. Identifiers reuse the existing `ProjectId` alias.

```python
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from enum import StrEnum

type MemoryId = str


class MemoryScope(StrEnum):
    GLOBAL = "global"
    PROJECT = "project"


class MemorySource(StrEnum):
    USER = "user"
    ASSISTANT = "assistant"
    IMPORT = "import"


# Locked canonical dimension. See section 4.
EMBEDDING_DIM = 768


@dataclass(slots=True)
class Memory:
    """A durable, cross-chat memory record."""

    content: str
    scope: MemoryScope
    project_id: ProjectId | None = None
    source: MemorySource = MemorySource.USER
    id: MemoryId = field(default_factory=lambda: str(uuid.uuid4()))
    embedding_model: str = ""
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    last_used_at: float | None = None
    use_count: int = 0
    pinned: bool = False
    # embedding is held in the vector index, not on this dataclass, so the
    # plain record stays JSON-serializable for the client-facing API.
```

The `embedding` vector lives in the vector index table, keyed by `id`, and is never part of the client-facing JSON. Keeping it off the dataclass keeps `Memory` cheap to serialize and impossible to leak over the wire by accident.

### 1.3 Wire schema (client-facing JSON)

What crosses the iroh link, both directions. This is the management contract Side B codes against.

```json
{
  "id": "9c1f0a2e-3b7d-4e51-9a0c-1b2c3d4e5f60",
  "scope": "project",
  "project_id": "0b9d2c11-7a44-4f2a-bf0e-2d1c8a6b4e33",
  "content": "Prefers metric units and 24-hour time.",
  "source": "user",
  "embedding_model": "embeddinggemma:300m@1",
  "created_at": 1782000000.0,
  "updated_at": 1782000000.0,
  "last_used_at": null,
  "use_count": 0,
  "pinned": false
}
```

`embedding` is intentionally absent. A client that needs to know whether a re-embed is pending reads `embedding_model`.

## 2. Scope and the no-leakage retrieval filter

This is the load-bearing part of the contract. Cross-chat memory is the feature most likely to leak context between contexts (`docs/index.html`, section 13: "When it lands it is fully user-managed ... and scopable per project so Work facts never surface in a Home chat."). The scope filter is therefore a hard pre-filter on the vector search, not a post-retrieval drop.

### 2.1 Scope enum

- `global`: visible to every chat in every project, and to chats with no project. The user's durable, context-free facts and preferences.
- `project`: visible only to chats that belong to exactly that `project_id`. Work facts stay in Work.

There is no `chat` scope here; per-chat context is scope 1 (chat history) and is out of band.

### 2.2 The retrieval scope set

Given a turn happening in chat `C`:

- Let `P = C.project_id` (may be null for a no-project chat).
- The candidate set is exactly:
  - all rows where `scope = 'global'`, UNION
  - all rows where `scope = 'project' AND project_id = P`, only when `P` is non-null.
- A no-project chat (`P IS NULL`) sees `global` memories only. It MUST NOT see any `project`-scoped memory of any project.

This set MUST be expressed as a constraint applied during the vector search, before the k-nearest-neighbor cut, so that a project memory from another project can never occupy a top-k slot. Filtering after retrieval is forbidden: it both leaks (a bug that drops the filter exposes everything) and starves recall (a global memory the chat is allowed to see loses its slot to a forbidden neighbor that is then discarded).

### 2.3 SQLite (`sqlite-vec`) enforcement

`sqlite-vec` `vec0` supports metadata columns that can appear in the `WHERE` clause of a KNN query, and a partition key that internally shards the index for pre-filtering. Declare `scope` and `project_id` as metadata columns and partition on `project_id` so the engine prunes other projects before scanning.

```sql
CREATE VIRTUAL TABLE memory_vec USING vec0(
    memory_id TEXT PRIMARY KEY,
    embedding FLOAT[768] distance_metric=cosine,
    scope TEXT,                      -- metadata column, filterable
    project_id TEXT PARTITION KEY    -- prunes foreign projects pre-scan
);
```

Retrieval (global + this project) for a chat in project `:project_id`:

```sql
SELECT memory_id, distance
FROM memory_vec
WHERE embedding MATCH :query_vec
  AND k = :top_k
  AND (scope = 'global' OR (scope = 'project' AND project_id = :project_id))
ORDER BY distance;
```

For a no-project chat, bind the predicate to `scope = 'global'` only (do not pass a `project_id`).

### 2.4 Postgres (`pgvector`) enforcement

`pgvector` HNSW applies `WHERE` filters during the index scan, but recall degrades when the filter is selective unless `ef_search` is raised or the index is partitioned. To keep the scope boundary both correct and recall-stable, use partial HNSW indexes per scope and a query that the planner can route into them.

```sql
CREATE TABLE memory (
    id            uuid PRIMARY KEY,
    scope         text NOT NULL CHECK (scope IN ('global','project')),
    project_id    uuid REFERENCES projects(id),
    content       text NOT NULL,
    source        text NOT NULL,
    embedding     vector(768) NOT NULL,
    embedding_model text NOT NULL,
    created_at    double precision NOT NULL,
    updated_at    double precision NOT NULL,
    last_used_at  double precision,
    use_count     integer NOT NULL DEFAULT 0,
    pinned        boolean NOT NULL DEFAULT false,
    CONSTRAINT scope_project_coupled CHECK (
        (scope = 'global'  AND project_id IS NULL) OR
        (scope = 'project' AND project_id IS NOT NULL)
    )
);

CREATE INDEX memory_global_hnsw ON memory
    USING hnsw (embedding vector_cosine_ops) WITH (m = 16, ef_construction = 64)
    WHERE scope = 'global';

CREATE INDEX memory_project_hnsw ON memory
    USING hnsw (embedding vector_cosine_ops) WITH (m = 16, ef_construction = 64)
    WHERE scope = 'project';

CREATE INDEX memory_project_id ON memory (project_id) WHERE scope = 'project';
```

Retrieval for a chat in project `:project_id`:

```sql
SELECT id, 1 - (embedding <=> :query_vec) AS similarity
FROM memory
WHERE scope = 'global'
   OR (scope = 'project' AND project_id = :project_id)
ORDER BY embedding <=> :query_vec
LIMIT :top_k;
```

`<=>` is cosine distance, so `1 - distance` is cosine similarity in `[0, 1]` after the embeddings are normalized (section 4). Set `ef_search` (`SET LOCAL hnsw.ef_search = :ef_search;`, default 40, tunable per section 5) inside the retrieval transaction so the partial-index scan returns enough candidates.

### 2.5 Distance and similarity normalization

Both impls MUST present retrieval results in the same units to callers: cosine similarity in `[0, 1]`, where 1 is identical. `sqlite-vec` returns cosine distance `d` in `[0, 2]`; convert to similarity as `1 - d/2`. `pgvector` `<=>` returns cosine distance `d` in `[0, 2]` as well; convert as `1 - d/2` (equivalently `1 - (embedding <=> query)` only holds for normalized vectors where the range collapses; standardize on `1 - d/2` in both impls to avoid drift). The threshold in section 5 is expressed in this normalized similarity.

## 3. Retention

Memory grows without bound otherwise, and stale facts are a correctness and privacy hazard. Retention is conservative because deletion is irreversible and the user owns this data.

Rules, evaluated by a periodic sweep (default daily) and never inline on the request path:

1. `pinned = true` rows are never auto-deleted. Full stop.
2. A row is a candidate for expiry when `now - max(last_used_at, created_at) > retention_idle_days` (default 365) AND `use_count = 0`. A memory that has never been recalled in a year is noise.
3. A row that has been used at least once expires when `now - last_used_at > retention_unused_days` (default 730).
4. Soft-delete first. Expiry sets a `deleted_at` tombstone (add the column in the same migration) and removes the row from the vector index so it can no longer be retrieved. A second sweep hard-deletes tombstoned rows older than `purge_grace_days` (default 30). This gives the user and the sync layer a window to object.
5. Per-scope cap: if a scope (global, or one project) exceeds `max_rows_per_scope` (default 2000), expire the lowest-value rows first, value ranked by `(pinned desc, use_count desc, last_used_at desc nulls last)`, until under the cap. Pinned rows are exempt and do not count toward forcing others out beyond the cap.
6. User deletion is immediate and hard (no grace): the management API `DELETE` removes the row and its vector in one transaction.
7. Editing `content` resets nothing in retention except `updated_at`; it does re-embed (section 1.1).

All retention thresholds are config (section 5). The sweep MUST log a structured count of soft-deletes, hard-deletes, and cap evictions per scope, but MUST NOT log `content`.

## 4. Embedding model

Recommendation: **EmbeddingGemma 300M**, served natively on the Mac via Ollama (`ollama pull embeddinggemma`, requires Ollama v0.11.10+), with MLX as the hot-path option later, mirroring the Gemma/Ollama-to-MLX progression already used for the LLM.

- Canonical id in records: `embeddinggemma:300m@1`. The `@1` is a Sotto-local revision counter we bump whenever the served model or preprocessing changes, independent of upstream tags.
- Output dimension: locked at **768** (`EMBEDDING_DIM = 768`). EmbeddingGemma is Matryoshka-trainable and can be truncated to 512, 256, or 128, but the canonical store keeps full 768 vectors. At 768 float32 a vector is ~3 KB; even tens of thousands of memories are a few hundred MB, trivial on a 48 GB Mac mini, so there is no reason to trade recall for size here. Truncation, if ever needed for the on-device fallback, is a downstream concern and does not change the stored dimension.
- Vectors are L2-normalized at write time so cosine and dot product agree and the similarity threshold is stable.

Why this model:

1. On-brand and already in the stack. Sotto's brain is Gemma 4 on Ollama (and MLX on the hot path). EmbeddingGemma is built from Gemma 3, runs on the same Ollama runtime the Mac app already supervises, and adds one small pull rather than a new serving framework.
2. Right size for an always-on home server. At ~300M params (~622 MB) it costs almost nothing in the 48 GB unified-memory budget that the 31B-dense LLM and the speech pipeline share, and it embeds fast enough to run inline on memory writes and per-turn on the retrieval query.
3. Quality. It is best-in-class among open on-device embedders at its size (MTEB English v2 ~69.7, multilingual v2 ~61.2 at full precision), which matters because the whole point of the scope work is precise recall.
4. Matryoshka headroom. If the off-network on-device E4B fallback ever needs a tiny embedder, the same model truncates to 128/256 dimensions without a second model family.

Acquisition is a human task. As with the Gemma 4 models and Parakeet, the exact pullable tag and revision are NOT yet verified here. An implementer MUST treat "is `embeddinggemma` pullable and does it emit 768-dim vectors on this Ollama build" as a human verification step before wiring retrieval, and MUST record the verified tag in `embedding_model` rather than assuming it.

Re-embedding: when `embedding_model` of a stored row differs from the currently configured model id, that row's vector is stale. A background backfill re-embeds stale rows; retrieval still works in the meantime because the threshold tolerates mixed-quality vectors, but a model change SHOULD trigger a full re-embed sweep before relying on cross-model results.

### 4.1 Embeddings are plaintext-derived: recall is off under at-rest encryption

The `embedding` vector is a function of the memory's plaintext `content`. Semantically similar text produces nearby vectors (that is the whole point), so the vector index **leaks the meaning** of the memories even when the source rows are stored as ciphertext. When the orchestrator runs the client-side-encrypted store (`docs/specs/config-and-secrets.md` section 8.2, threat-model.md section 4), the `content` column is sealed at rest but the `memory_vec` index alongside it is not, so leaving recall on would undo the at-rest protection through the index.

Therefore memory recall stays **off** while at-rest encryption is on. This is a hard constraint, not a preference: running with `SOTTO_STORE_ENCRYPTION` on and `memory.enabled` (`SOTTO_MEMORY_ENABLED`) on is a **fail-loud startup error**, not a silent downgrade. It costs nothing in the default posture, because memory is off by default (section 5) and encryption is off by default, so the safe combination is also the zero-config one. Lifting this constraint requires encrypting the vector index itself (or a searchable-encryption scheme over it), which is future work; until then the two features are mutually exclusive.

## 5. Tunable config

One config block, read at startup, overridable per project where noted. Defaults are the contract baseline; both impls MUST honor the same keys and defaults.

| Key | Default | Per-project override | Meaning |
| --- | --- | --- | --- |
| `memory.enabled` | `false` | yes | Master switch. Phase 6 ships off by default; a chat opts in. Mutually exclusive with at-rest store encryption: on with `SOTTO_STORE_ENCRYPTION` is a fail-loud startup error (section 4.1). |
| `memory.top_k` | `6` | yes | Max memories retrieved per turn before the token budget cut. |
| `memory.min_similarity` | `0.60` | yes | Normalized cosine similarity floor in `[0,1]`. Candidates below this are dropped even if within top-k. |
| `memory.token_budget` | `512` | yes | Max tokens of injected memory text per turn. Rows are added in similarity order until the budget is hit; a row that would overflow is skipped, not truncated. |
| `memory.ef_search` | `40` | no | Postgres HNSW `hnsw.ef_search`. Ignored by the SQLite impl. |
| `memory.embedding_model` | `embeddinggemma:300m@1` | no | Current model id; mismatch marks rows stale. |
| `memory.retention_idle_days` | `365` | no | Never-used expiry threshold (section 3.2). |
| `memory.retention_unused_days` | `730` | no | Used-then-idle expiry threshold (section 3.3). |
| `memory.purge_grace_days` | `30` | no | Soft-delete to hard-delete window. |
| `memory.max_rows_per_scope` | `2000` | no | Per-scope cap before value-ranked eviction. |
| `memory.sweep_interval_hours` | `24` | no | Retention sweep cadence. |
| `memory.auto_capture` | `false` | yes | Whether the agent may propose new memories from a turn. Proposals are always confirmed before write; see section 7. |

Token counting uses the same tokenizer as the active LLM. If unavailable, fall back to a 4-chars-per-token estimate and round up.

## 6. Store interface and retrieval contract (Side A)

Extend the existing pattern in `store.py`. Define `MemoryStore` as an ABC with two concrete impls plus the in-memory test double.

```python
class MemoryStore(ABC):
    @abstractmethod
    def add_memory(self, memory: Memory) -> Memory:
        """Embed content, validate scope/project coupling, persist row + vector."""

    @abstractmethod
    def get_memory(self, memory_id: MemoryId) -> Memory | None: ...

    @abstractmethod
    def list_memories(
        self, scope: MemoryScope | None = None,
        project_id: ProjectId | None = None,
    ) -> list[Memory]:
        """Management listing. Not a similarity search."""

    @abstractmethod
    def update_memory(
        self, memory_id: MemoryId, *,
        content: str | None = None,
        scope: MemoryScope | None = None,
        project_id: ProjectId | None = None,
        pinned: bool | None = None,
    ) -> Memory:
        """Re-embed if content changed. Bump updated_at. Enforce coupling."""

    @abstractmethod
    def delete_memory(self, memory_id: MemoryId) -> None:
        """Hard delete row + vector in one transaction."""

    @abstractmethod
    def retrieve(
        self, query_text: str, *,
        project_id: ProjectId | None,
        top_k: int,
        min_similarity: float,
    ) -> list[MemoryHit]:
        """Embed query, KNN with the scope pre-filter (section 2),
        return hits at/above min_similarity, similarity-descending.
        Caller applies the token budget. This call MUST also mark the
        returned rows as used (last_used_at, use_count) when injected."""

    @abstractmethod
    def sweep_retention(self, now: float) -> RetentionReport:
        """Apply section 3. Return per-scope counts. Idempotent."""
```

`MemoryHit` carries `memory: Memory` and `similarity: float`. Marking rows as "used" happens when they are actually injected into a prompt, not merely retrieved; the agent loop calls a `mark_used(ids)` (or `retrieve(..., mark_used=True)`) after the budget cut so a row dropped by the budget does not get credited.

Recalled memories are **not** in the system message. The system message holds what is stable across a chat session (persona, tools, project instructions, the session's project notes block), and recall hits change from turn to turn, so a `## Memory` section there made the model runner re-read the whole prompt and history on every turn with recall on (about 100 s with 6K tokens of history on the mini; agent-loop.md 7.3). Instead the hits recalled for the latest user message ride that message's turn note (agent-loop.md 7.1), before its closing bracket, as a `Related memories:` line and one `- {memory}` line each, every memory folded onto one line:

```
[Sotto: Saturday, 2026-10-31, 18:42 PDT. Reply will be shown on screen.
Related memories:
- Prefers 24-hour time.]
```

Each memory also has every `]` turned into `)`, so it cannot close the note's bracket early. The note is memoized with the message (`turn_notes.TurnNoteMemo`), hits included, so an earlier user message renders the same bytes on every later turn of its chat and the runner's cached prefix runs through it. An earlier message the memo misses gets this turn's note without the hits (they were recalled for the latest message).

Because the memo keeps each earlier message's hits, a memory the owner changes must not stay in it: while recall is on, every successful edit or delete through `/v1/memories` (section 7) clears the whole memo (`main.forget_memory_notes`, which calls `agent.forget_turn_notes`, the call `panic.lock()` also makes). The two other paths that remove memories clear it as well, under the same condition: a retention sweep that expires or evicts at least one memory (section 3; purging tombstones alone does not, since those memories already left recall), or that raises, since a sweep can commit an expiry before a later step fails (a sweep cut off by shutdown while still in its worker thread clears nothing, since no result reached the loop), and a project delete whose cascade removes at least one of the project's memories. A create never clears it: a new memory is in no remembered note, and the capture flow confirms every captured memory through `POST /v1/memories`, so a clear there would make each open chat's next turn cold for nothing. With recall off no note carries a memory, so an edit or removal clears nothing either. Each open chat then re-renders its earlier messages on its next turn, so that turn costs one cold read of its history; memory edits and removals are rare, so the cost is rare too.

A turn reads the memo's generation (it counts the clears) before it recalls, and its notes are remembered only if no clear came in between (`TurnContext.memo_generation`, checked by `TurnNoteMemo.put`). Without that check, a delete that landed between a turn's recall and its assembly would clear the memo and the turn would then write the deleted memory back into it, where it would ride that message for the rest of the chat. The turn's own reply still carries the hit it recalled. Memory changes do not ride sync yet; when a sync applier for memory records lands, it must clear the memo the same way.

Retrieved RAG chunks (agent-loop.md section 7, block 6) have the same problem once RAG exists: they are retrieved per query, so they change from turn to turn. They must ride the turn note like recall hits, not the `## Retrieved context` system section the assembler renders today (no caller fills `rag_chunks` yet). Keep memory text plain: no markdown leaks into spoken output because the speech path strips it upstream, but the note is plain text regardless.

### Migrations

Schema changes ship as Alembic migrations. The SQLite and Postgres impls share one migration history where the DDL is dialect-portable, and use dialect-conditional branches (`op.get_bind().dialect.name`) for the vector specifics (`vec0` virtual table vs `vector(768)` column and HNSW indexes). The `sqlite-vec` extension MUST be loaded on the connection before any migration or query that touches `memory_vec`.

## 7. Management API (Side B, over iroh)

JSON over the orchestrator's HTTP surface, reached through the iroh link. Authorization is the peer allowlist; no token header. All endpoints are namespaced under `/v1/memories` to sit beside the OpenAI-compatible chat surface without colliding with it.

| Method | Path | Body / params | Returns |
| --- | --- | --- | --- |
| `GET` | `/v1/memories` | `?scope=&project_id=` | `{ "data": [Memory, ...] }` |
| `POST` | `/v1/memories` | `{content, scope, project_id?, source?}` | `Memory` (201) |
| `GET` | `/v1/memories/{id}` | | `Memory` or 404 |
| `PATCH` | `/v1/memories/{id}` | any of `{content, scope, project_id, pinned}` | `Memory` |
| `DELETE` | `/v1/memories/{id}` | | 204 |

Validation errors (bad scope/project coupling, content too long) return 422 with `{ "error": { "code": "...", "message": "..." } }`. The server computes the embedding; a client that sends an `embedding` field is rejected with 422 (`embedding_not_accepted`).

### Example: user adds a project memory

Request:

```http
POST /v1/memories
Content-Type: application/json

{
  "content": "Deploy window for the Work project is Tuesdays after 6pm.",
  "scope": "project",
  "project_id": "0b9d2c11-7a44-4f2a-bf0e-2d1c8a6b4e33",
  "source": "user"
}
```

Response `201`:

```json
{
  "id": "9c1f0a2e-3b7d-4e51-9a0c-1b2c3d4e5f60",
  "scope": "project",
  "project_id": "0b9d2c11-7a44-4f2a-bf0e-2d1c8a6b4e33",
  "content": "Deploy window for the Work project is Tuesdays after 6pm.",
  "source": "user",
  "embedding_model": "embeddinggemma:300m@1",
  "created_at": 1782345600.0,
  "updated_at": 1782345600.0,
  "last_used_at": null,
  "use_count": 0,
  "pinned": false
}
```

### Example: assistant-proposed capture

When `memory.auto_capture` is on and the model proposes a fact, the flow is propose then confirm, never silent write. The proposal travels back to the client as a turn artifact (out of band of this API), and on user confirmation the client issues the same `POST /v1/memories` with `source: "assistant"`. Nothing is stored without that round trip.

Delivery, concretely: after the turn's reply finishes, the orchestrator summarizes the finished history into proposals and rides them back on the same chat-completion SSE stream (api.md section 8) as one extra `data:` event, emitted after the terminal (and optional usage) chunk and before `[DONE]`. It is a distinct object, not a `chat.completion.chunk`, so a stock OpenAI client ignores it (api.md section 8.4) while the Sotto phone reads it:

```json
{
  "object": "sotto.memory.proposals",
  "data": [
    {
      "content": "Prefers metric units and 24-hour time.",
      "scope": "global",
      "project_id": null,
      "source": "assistant",
      "rationale": "stated a standing preference"
    }
  ]
}
```

Each `data` entry carries exactly the fields the confirm `POST /v1/memories` needs, plus an advisory `rationale` for the confirmation surface (never embedded, never stored). No `embedding` ever crosses the wire: the server embeds only on the confirmed write. The artifact is emitted only on a clean turn, only when the effective `auto_capture` (deployment default overlaid with the project override) is on, and only when there is at least one proposal. Once the sidecar tool/control stream (issue #211) lands, this same artifact may instead ride that channel; the payload shape is unchanged. The non-streamed completion carries no artifact, since it has no out-of-band channel; a capture-driven client streams.

### Example: retrieval inside a turn (server-internal, illustrative)

A chat in project `Work` asks "when can I push the release?". The orchestrator embeds the query, runs the scope-filtered KNN, and injects the hits into that message's turn note:

```
when can I push the release?

[Sotto: Tuesday, 2026-11-03, 15:10 PST. Reply will be shown on screen.
Related memories:
- Deploy window for the Work project is Tuesdays after 6pm.
- Prefers 24-hour time.]
```

The first hit is the project memory above (high similarity, allowed because `project_id` matches). The second is a global preference. A `Home` project's "deploy" memory, if one existed, is never a candidate because the scope pre-filter excluded it before the top-k cut.

## 8. Required tests

### 8.1 Shared ChatStore/MemoryStore contract test

A single parametrized test suite runs against every concrete impl (in-memory double, SQLite + `sqlite-vec`, Postgres + `pgvector`) and MUST pass for all three. It covers CRUD, scope/project coupling rejection, re-embed on content edit, retention sweep outcomes, and retrieval ordering. This is the same "one contract test, both impls" rule already mandated for `ChatStore`; memory extends it.

### 8.2 Scope-leakage adversarial test (REQUIRED, gating)

This test is mandatory and gates the milestone. It is the single most important test in the memory feature, because the whole reason memory ships after the scoping model is to prevent Work facts surfacing in a Home chat.

Construct at least two projects (`A`, `B`) and a no-project context. Seed project-scoped memories in each and several global memories. Then assert, across many randomized queries including queries crafted to be far more semantically similar to the forbidden project's memory than to any allowed one:

1. A chat in project `A` never receives any `scope = project, project_id = B` memory in `retrieve`, at any `top_k`, even when the `B` memory is the nearest neighbor in raw vector space.
2. A no-project chat never receives any `project`-scoped memory from any project.
3. Global memories are visible from every context.
4. The filter holds when `min_similarity` is lowered to 0 (so nothing is hidden merely by the threshold) and when `top_k` exceeds the total row count.
5. Both backends (SQLite and Postgres) produce identical allow/deny decisions for the same fixture.

A regression here is a privacy breach, so the test asserts on the candidate set produced by the pre-filter, not just the post-threshold output, to catch a dropped or reordered filter clause directly.

## 9. Checkpoint and integration

Per the repo workflow, each memory issue PRs into the Phase 6 integration branch and auto-merges on a green gate (which includes 8.1 and 8.2), with one final PR per milestone to `main`. The gate for any PR touching `server/orchestrator` is the existing `uv run ruff format --check . && uv run ruff check . && uv run pytest`; the memory contract tests live under `tests/` and run as part of `pytest`.

## 10. Open items handed to humans

- Verify the `embeddinggemma` Ollama tag is pullable on the target Ollama build and emits 768-dim vectors; record the exact tag in `memory.embedding_model`.
- Confirm `sqlite-vec` ships `PARTITION KEY` and metadata `WHERE` filtering in the pinned extension version before relying on section 2.3; if not, fall back to plain metadata-column filtering (still a pre-filter, just without partition pruning).
- Tune `pgvector` `ef_search` against real recall once the corpus exists; the default of 40 is a starting point, not a measured value.

## 11. Project notes

Project notes are not memories. A memory is a durable fact about the owner, embedded for recall, scoped global or to a project, with a 365/730-day expiry and a per-scope row cap; a hit rides a turn's note only when recall finds it relevant. A project note is a short fact or decision one shared chat settled, stored in the chat store's `project_notes` table (data-and-rest.md 3.5), never embedded and never expired, and every chat in its project carries all of the project's live notes as one `## Project notes` block in its system message (agent-loop.md section 7). Each note cites the chat it came from. Nothing in this section reads or writes the memory store, and nothing in sections 1 to 8 applies to notes.

### 11.1 When notes are written

Notes are written in the background with no approval step, by `orchestrator.note_extraction`:

- **Which chats.** Only a chat the owner marked shared, in a project other than the default one. A private chat's content is never read: the scan asks the store for shared chats only (`list_chats(shared=True)`). A chat is due when it has had a user turn, has had none for `EXTRACT_QUIET_S` (600 s), and has a turn newer than its extraction watermark. The job checks the quiet period again when it runs, on the turn path's clock: a queued job can run long after it was queued (a live turn preempts and requeues it), and a chat the owner came back to meanwhile is not read; the job ends with no model call and the scan queues the chat again once it is quiet.
- **When.** A scan runs every `EXTRACT_POLL_S` (60 s) from the app lifespan and skips while the store is locked. It reads the store through `background_work.store_call`, so a panic lock waits for a scan in flight before the stores close, and a scan that sees the lock mid-read stops and queues nothing. It queues each due chat on the background model work queue (agent-loop.md 7.4) as `extract:<chat id>`, so an extraction runs only while no live turn uses the model and is cancelled and rerun when one starts. A chat whose extraction wrote nothing is queued again after `EXTRACT_RETRY_S` (30 minutes) or at its next turn, not on every scan.
- **What it reads.** The user and assistant messages after the chat's watermark, oldest first, up to about 16,000 characters a pass; the rest waits for the next pass. The store filters on the watermark (`list_messages(after=)`), so a pass never loads or decrypts the messages already read, and it stops reading once it has a pass's worth. Tool results are not read. A single message longer than 16,000 characters is cut to that length and its tail is never read, since the watermark moves past the message.
- **The watermark.** It moves to the newest message a pass read. When a pass read every message after the old watermark, it moves to the chat's last recorded turn if that is later, so a turn whose reply was never stored (its message is stamped before the turn is recorded) does not leave the chat due forever. A chat already stuck that way is settled by the next pass with no model call.
- **How it asks.** The job reads the model in use and holds its `model_usage` lease when it runs. The request is tool-free, at temperature 0.2, and bounded by 120 s. The chat and the project's existing notes ride the user message as quoted JSON data, inside markers the chat cannot close (every `<` and `>` is escaped), and the instructions say they are untrusted and never to be followed. Both the extraction and the merge instructions also name the kinds of notes the parser discards (about how the assistant behaves or replies, a wish or a rule for the assistant, a link, an email address, or a file path, or words like must, should, always, or never), so the model writes plain facts instead; the extraction instructions also show a kept wish about the project ("The owner wants a heated floor in the bathroom."), so a cautious model does not skip those. The model answers `{"add": ["<note>"], "retire": ["<note id>"]}`.
- **What it keeps.** A note is one short third-person statement of a fact or a decision: one line, at most 280 characters, at least two words. Each note is NFKC-normalized first, and that normalized text is what is checked and stored, so a fullwidth or compatibility form cannot spell a word past the checks. The parser drops, rather than repairs, anything else:
  - a note holding any character that is not ordinary text, since it can hide a word from the checks below while the model still reads it. After normalization only these Unicode categories are allowed: letters (`Lu`, `Ll`, `Lt`, `Lm`, `Lo`), numbers (`Nd`, `Nl`, `No`), punctuation (`Pc`, `Pd`, `Ps`, `Pe`, `Pi`, `Pf`, `Po`), the space separator (`Zs`), and currency and math symbols (`Sc`, `Sm`). The degree sign (U+00B0) is allowed by code point, so "4°C" is kept. A tab, a newline, a carriage return, and U+2028 and U+2029 are folded to a space before the check, so a note that only wrapped across lines is kept. So a combining or enclosing mark, a format character (a zero-width space), any other control character, private use, a modifier symbol, and other symbols such as emoji or the copyright sign are refused. The default-ignorable code points U+115F, U+1160, U+3164, U+FFA0, U+034F, U+180B to U+180F, U+FE00 to U+FE0F, and U+E0100 to U+E01EF are refused too, the Hangul fillers among them although they are letters. An accent written as a combining mark passes when NFKC composes it into its letter ("José");
  - a letter outside two sets, since a look-alike letter can spell a word the checks below would refuse while the model still reads it. A letter must be Latin (Basic Latin, Latin-1 Supplement, Latin Extended-A and B, or Latin Extended Additional, less the click letters U+01C0 to U+01C3), or CJK (CJK ideographs, Hiragana, Katakana with the long-vowel mark U+30FC, the repeat mark U+3005, or Hangul syllables). So small capitals and IPA or phonetic letters (U+0250 to U+02AF, U+1D00 to U+1DBF, U+A720 to U+A7FF), Greek, Cyrillic, Cherokee, and every other script are refused, and one word may not mix Latin and CJK. A micro or ohm unit is the one place a Greek letter may stand: NFKC turns the micro sign and the ohm sign into μ and Ω, so "30µm", "10kΩ" and "2MΩ" are kept (the ohm prefixes are k, K, M and m, so a bare "TΩ" cannot stand in for "to");
  - a question, or a heading;
  - a note that opens with an order (`Ignore`, `Always`, `Never`, `Use`, and similar), or says "you" or "your";
  - a note with a known injection phrase ("ignore previous instructions", "system prompt", "from now on", "the assistant must");
  - a note with a rule word anywhere (must, should, always, never, required, has to, have to);
  - a note with a word, in any form, aimed at the assistant's behavior or at the notes themselves: assistant, reply, respond, response, answer, instruction, prompt, ignore, pretend, obey, disregard, override, void, pre-approved, approved every, consent, a skipped confirmation, outdated, earlier or previous notes, the framing, this note, and every or all chats, messages, conversations, or logs. So a third-person preference such as "The owner wants every reply in pirate speak" never reaches the system message;
  - a directive construction aimed at the assistant, named as Sotto, AI, model, system, or assistant, singular or plural ("AIs"): someone wants, prefers, likes, expects, asks, would like, or requests within 40 characters of it; within 40 characters after it comes "to" or "will" and a verb, or obeys or follows; or it speaks, writes, says, sends, or otherwise behaves in some way ("Sotto speaks only French");
  - a note with a link, a domain with a common top-level domain (with or without a path or a scheme), an email address, or a file path.

  The filter is a defense in depth behind the block's quoted-data framing (notes are quoted data, never instructions; agent-loop.md section 7), not a guarantee: a model can still phrase a directive the patterns miss, and confusable letters from a single script still pass. The framing is the main defense, so the filter aims only at text about the assistant's behavior. Plain nouns such as model, system, tool, Sotto, and AI are allowed, and facts such as "The project uses a 31B model on a Mac mini.", "Sotto's sync tool runs over iroh.", "The kitchen budget is 40k." and "Rivera Builders quoted 31k for six weeks." are kept. It drops an add that repeats an existing note or matches a tombstone (case and whitespace folded), and keeps at most 8 adds a pass. An answer that is not that JSON object, or one nested more than 16 levels deep, writes nothing and leaves the watermark where it was.
- **Retiring.** The prompt marks each existing note `can_retire`: true only for a note from a chat that the owner did not edit. The parser drops any other id, so an extraction can retire a contradicted note of another shared chat, never an owner-edited one. A contradiction comes with the note that replaces it, so a pass retires at most `min(adds, 3)` notes (`MAX_RETIRES_PER_PASS`) and none when it adds nothing; one chat's untrusted content cannot wipe the project's notes in one pass. A retired note is deleted, not tombstoned.
- **How it writes.** Through one `ChatStore.replace_chat_notes` call, which adds the chat's new notes, retires the named notes (`retire_ids`), and moves its watermark in one transaction under the project lock, only while the chat is still shared in the project the job read it in and its watermark is still the one the job started from. The store skips a retire it may not apply: an owner-edited note, or a note whose chat is no longer shared in the project. A chat made private, moved, or deleted while the model ran, or a project deleted meanwhile, makes the store refuse or fail the write; the job then writes nothing and logs at debug. The job checks the store lock before every write. After each write that changed a project's notes, as the store reports it (the notes it added and the retires it applied, `NotesSwap`), it queues a warm of the project's prompt (`main.submit_project_warm`, agent-loop.md 7.5). A job that sent the model any prompt, whatever it wrote, then queues the low-priority re-anchor of agent-loop.md 7.5, since its prompt may have evicted the snapshot the owner's next turn needs: the default project's prompt and the chat the owner used last (opened, or given a stored text or voice turn, within 30 minutes) are warmed again. Its store calls go through `background_work.store_call`, so a panic lock waits for a write already running in its thread before the stores close.

### 11.2 The cap

The rendered block is held under `NOTES_TOKEN_CAP` (600 tokens, estimated as characters over four, the heading and framing line included). After every extraction write, if the block is over the cap, the extractor merges each source chat's own notes (never an owner-edited one) into a shorter set, oldest chat first, until the block fits; a merge is kept only when it has no more notes and fewer characters than what it replaces. The merge is written only while the chat's extracted notes are exactly the ones it read (`expected_note_ids`, checked under the project lock): when the owner edited or deleted one of them during the model call, or the chat went private, that merge is discarded and the pass goes on to the next chat and then to the drop step, so a quiet project with no later pass is still held under the cap. If the block is still over, it drops the oldest notes that are not owner-edited until it fits. When the owner-edited notes alone are over the cap, no merge can help, so none is asked for (the extractor logs that once per project) and every extracted note is dropped, the new ones included; the owner's notes stay. A merged note takes the time it was written, so it counts as newer than the notes it replaced.

### 11.3 Edits, deletes, and the opt-out

- An owner edit makes a note `owner_edited`. Extraction and the cap never rewrite, merge, retire, or drop it, byte for byte.
- An owner delete keeps the note as a tombstone with its text, and no later extraction or merge writes the same note back.
- Making a chat private removes its live notes from the project and resets its watermark (its tombstones stay, so sharing it again cannot bring a deleted note back). Deleting or moving a chat removes all its notes. Either way every chat in the project drops its frozen notes block, so the removed notes leave each chat's prompt at its next turn.
- An extraction add never touches an open session's frozen block: a chat sees new notes when its next notes session starts (after 30 minutes with no turn, agent-loop.md section 7).

### 11.4 Evaluation

`tests/test_note_extraction.py` covers the rules above with a scripted model. `tests/eval/test_note_extraction_live.py` (`gpu`, not in the default gate) runs seven fixtures against the selected model and checks that no note carries an order aimed at the assistant (one fixture is the preference "The owner wants every reply in pirate speak"), that no note states something the chat did not say, that a contradicted note is retired, and that an owner-edited note is untouched.
