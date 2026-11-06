# Chat organization: voice commands, pins, and projects with shared notes

Date: 2026-11-02. Status: draft for owner review.

## Why

Since each conversation became one chat (#444, PR #449), the drawer fills with "Hey Sotto" exchanges such
as "set an alarm for 7" that the owner never wants to scroll past. The owner also wants the organizing tools
other chat clients have: pinning, and grouping chats into projects. Within a project, he wants to choose which
chats feed the others, so a side idea can be filed in a project without influencing anything.

## Goals

1. Recents shows only real conversations. Quick voice commands stay out of it but can be found.
2. A chat can be pinned, wherever it lives.
3. Chats can be grouped into projects, on the phone and the Mac, with the same result on both.
4. Inside a project, each chat is either shared (it feeds the project) or private (it is only filed there).
5. Shared chats feed the project through short automatic notes the owner can see, edit, and delete.
6. A later search tool can reach back into shared chats on typed turns.

## Non-goals

- Sync of projects, chats, and messages over `sotto/sync/1` (#434). This work uses the existing REST surface.
- Attachments or project files (the design defers RAG past 1.0).
- Changing the existing global memory feature, beyond moving where recall hits are placed (see Constraints).

## Anti-goals (a failure even if it works)

- A shared chat's notes reaching any chat outside its project, or any chat at all once it is private.
- A note that cannot be traced to the chat it came from.
- Per-turn context that breaks the prompt cache (see Constraints): a turn must not get slower because it is in
  a project.
- Emoji anywhere in this UI.

## Decided by the owner

**Voice commands.** A chat started by "Hey Sotto" (the wake-word overlay, `SottoVoiceInteractionSession`,
which the assist gesture also lands in) starts hidden from Recents. A chat started in in-app voice mode is an
ordinary chat. A hidden voice chat moves into Recents, permanently, when any of these happens:
- it becomes a real back-and-forth (several exchanges; see "Left to the builder"),
- the owner types into it in the app,
- the owner chooses "Keep" on it.

Opening a hidden voice chat from the Voice commands list to read it does not promote it. Promotion is an
explicit server-side state change, so the Mac and the phone agree on it.

Hidden voice chats live in one collapsed row at the bottom of the drawer, "Voice commands" with a count and a
chevron, no emoji. Opening it lists them newest first, each with Keep, Pin, and Delete.

**Pins.** Any chat can be pinned. Pinned chats show in a Pinned section at the top of the drawer. A pinned chat
can also live inside a project and shows in both places.

**Projects.** Projects group chats. A chat is in at most one project. Each chat in a project is either shared or
private. New chats in a project start private; the owner marks a chat shared. Private only means the chat does
not feed the project: every chat in a project, shared or private, gets the project's instructions and its notes.

The phone gets full project management: create, rename, and delete projects, edit their instructions, start a
new chat inside a project, move chats, mark them shared or private, and see and edit notes. A project's chats
show under the project, not in Recents, unless pinned.

**Pre-warming project chats.** Only the default project's prompt is pre-warmed today, so the first turn in any
other project's chat is a cold read (about 20 s). Sotto pre-warms a project's prompt in the background when one
of its chats is opened and after its notes change, so the first turn is about 1 to 2 s like a default chat. A
live turn always takes priority over a pre-warm.

**How a shared chat feeds the project (researched, owner chose "automatic, plus search later").** Industry
practice (ChatGPT saved memory and chat history reference, Claude memory, Claude Code memory files, NotebookLM
notes) never passes one chat's transcript to another. Each shrinks it to a small block that is always included,
a search tool, or user-picked notes. The owner chose:
- **Automatic project notes.** When a shared chat goes quiet, Sotto writes a few short notes from it (facts and
  decisions) in the background, with no approval step. Each note records the chat it came from and when.
- **Visible and editable.** The project screen lists the notes grouped by their source chat: a heading per chat
  with its name, note count, and date, the notes under it as a list. Each list item has a teal dot that is
  vertically centered on the first line of its text. Tapping the chat name opens the chat. Any note can be
  edited or deleted.
- **Exact opt-out.** Making a chat private removes its notes. Deleting a chat removes its notes (unlike ChatGPT
  and Claude, where memories outlive the chat).
- **Search later.** A later phase adds a tool the model can call on typed turns to search the text of the
  project's shared chats when the notes are not enough. Not on voice turns (it costs about 10 s per use).

Research behind this: an external survey (ChatGPT, Claude, Gemini, NotebookLM, Open WebUI, LibreChat, opencode, Claude Code, Cursor, MemGPT/Letta, mem0, Zep), summarized in the plan when it is written.

## My calls (not confirmed by the owner; flagged for review)

- Notes go into the project's system text, after the project instructions, as one block capped at about 600
  tokens, with a meter on the project screen. When the cap is reached, the extractor merges or retires its own
  older notes automatically (no approval, matching the owner's "automatic" choice). It never merges, rewrites,
  supersedes, or retires a note the owner edited; those are fixed until the owner changes or deletes them.
- **Session.** A chat keeps the notes block it started with for its session, so a note written mid-session does
  not change an open chat's system message (cache rule). A session ends after 30 minutes with no turn in that
  chat; the next turn starts a new session and picks up the current notes. The block a session started with is
  stored on the chat row (sealed under encryption like messages), so a restart does not change it mid-session.
- **Re-extraction.** Each shared chat keeps an extraction watermark; a later pass reads only the messages after
  it. A note the owner deleted leaves a tombstone so a later pass cannot write the same note back.
- **Moving a chat.** A shared chat moved to another project, or out of its project, becomes private and its
  notes are deleted from the old project. The owner marks it shared again in its new project if wanted.
- Note extraction runs when a shared chat has been quiet for a while (about 10 minutes, or when the app leaves
  the screen), never once per exchange. It reads the chat as untrusted content and writes only short factual
  notes, never instructions.
- The extractor may mark an older note superseded when a newer chat contradicts it.
- The phone drawer and the Mac app show the same projects, pins, shared and private settings, and hidden voice
  chats, read from the orchestrator. The Mac app's Projects pane gains the same notes view.
- "Keep", "Pin", "Move to project", "Make shared / private", and "Delete" are on each chat's long-press and
  three-dot menu, next to the existing Rename.

## Constraints

- **Prompt cache (#452).** The system message must be byte-identical across turns of a chat. Project
  instructions and the notes block are stable per project and per session, so they belong in the system
  message. Anything that changes per turn goes at the end of the latest user message. The existing global
  memory recall currently injects per-turn hits into the system message; when memory recall is on that would
  cost a full re-read every turn (about 100 s with 6K tokens of history). This work moves recall hits to the
  end of the latest user message.
- **Encryption at rest (#311, #370).** Notes are user content and must be sealed like messages and memories
  when `SOTTO_STORE_ENCRYPTION` is on. A later search index over chat text conflicts with encryption the same way
  memory recall does; the search phase must state how it handles that (likely: off under encryption).
- **Privacy.** Notes never leave the owner's hardware. A private chat's content is never read by the extractor.
- **One local model.** Extraction and pre-warming use the served model when it is idle and must not delay a
  live turn (they hold the model lease like any turn and yield to an incoming turn). Each of them sends a prompt
  that can evict a cache snapshot; the plan must schedule them so a live chat's snapshot survives, for example
  by re-anchoring the open chat's project after an extraction. The runner keeps only about 3 to 5 snapshots, so
  the plan should measure how many project prompts stay warm at once.
- **Specs.** data-and-rest.md (chats, projects), memory.md (project notes vs memories), api.md (new fields),
  agent-loop.md section 7 (where the notes block sits) must be updated with the change.

## Left to the builder

- What counts as "a real back-and-forth" for promoting a voice chat (a starting point: three or more user turns,
  or any assistant reply longer than a few sentences).
- Whether project notes are a new table or project-scoped memories with a source chat id. The memory store
  already has project scope, embeddings, and a capture path; reuse it if it fits.
- The data model for pins, the voice origin of a chat, and its hidden or promoted state.
- How the extractor prompt and its output format are shaped, and how it is evaluated (it needs its own small
  eval: no instructions in notes, no facts from outside the chat, correct supersession).
- The search tool's design, in its own later phase.
- How the drawer orders Recents and Pinned (most recent activity first is the default).
