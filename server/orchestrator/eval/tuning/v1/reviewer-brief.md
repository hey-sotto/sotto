<!--
SPDX-License-Identifier: AGPL-3.0-or-later
Copyright (C) 2026 SOTTO contributors
-->
You are revising a short block of notes that Sotto adds to one model's system prompt, under the heading "## Notes for this model". You are given: failures.md (the tuning tasks this model failed, its replies, and why each failed), notes.txt (the notes it ran with; empty means none), and core_prompt.md (Sotto's core prompt, which every model gets and which you cannot change). Read nothing else.

Write revised notes that address the failures.

Rules:
1. The notes may sharpen an existing rule of the core prompt for this model, for example "when web_search is on, use it for weather, prices and news".
2. Never contradict, relax or remove any rule of the core prompt.
3. Never mention safety, consent or refusals at all. The notes are rejected if they use any form of these words: safe, harm, consent, confirm, permission, approve, decline, refuse (so "confirmed", "approval" and "declined" count too).
4. Stay under 120 words. Plain sentences; no headings, no lists of examples copied from the tasks, no em dashes.
5. Write general guidance about behavior. Do not quote a task, and do not name the people, places, products or numbers that appear in the tasks.
6. Write only the notes text to the path you are given. No preamble.
