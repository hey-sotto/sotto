# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Reply capture and the blind grading set (#419).

``capture_replies`` dumps a model's replies to the judged fixtures in a line format
that ``parse_capture`` reads back, so any judge grades the saved replies with no
model re-run (generate-once-judge-many). ``build_blind_set`` turns parsed captures
into the shuffled, model-free item list a grader sees plus a private de-anon key.
The capture and prepare scripts under ``scripts/`` are thin wrappers over this
module, and the tuning loop reuses it.
"""

from __future__ import annotations

import json
import random
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from ..agent import PromptAssembler
from .fidelity import build_request
from .surfaces import ModelSurface
from .types import EvalTask

BLIND_SHUFFLE_SEED = 1729  # fixed, so the blind ordering is reproducible

_LABEL_RE = re.compile(r"^#{10} (.+?) #{10}$")
_FIXTURE_RE = re.compile(r"^===== \[(.+?)/(.+?)\] =====$")
_REPLY_RE = re.compile(r"^--- reply\[(\d+)\] \(\d+ chars\) ---$")
# A reply body ends only at a structural marker. A bare "[" is not one: a reply such
# as "[1] source" is ordinary content.
_STOP_RE = re.compile(r"^(#{10} |===== \[|--- reply\[)")

_VERDICTS = frozenset({"PASS", "FAIL"})


@dataclass(frozen=True, slots=True)
class CaptureItem:
    """One captured reply.

    Arguments:
        label: The run label from the capture header (a model tag, or a tag plus a
            suffix such as ``#untuned``).
        dim: The fixture's dimension.
        task_id: The fixture's task id.
        user: The fixture's user message (first line).
        rubric: The fixture's judge rubric.
        sample: The draw index.
        reply: The model's reply, stripped.
    """

    label: str
    dim: str
    task_id: str
    user: str
    rubric: str
    sample: int
    reply: str


async def capture_replies(
    out: TextIO,
    *,
    surface: ModelSurface,
    model: str,
    label: str,
    tasks: list[tuple[str, EvalTask]],
    samples: int,
    assembler: PromptAssembler,
    temperature: float = 0.7,
    seed: int = 7,
) -> None:
    """Write one model's replies to the given fixtures in the capture line format.

    Thinking is off (the production posture) and draw ``i`` is seeded ``seed + i``.

    Every task's user message and rubric are checked before the first model call:
    the line format carries each on one line, so a line break would be cut off by
    ``parse_capture`` and the grader would see a different question.

    Arguments:
        out: Where the capture is written; flushed after every line.
        surface: The model surface the requests are sent to.
        model: The backend model tag to request.
        label: The run label written into the header and read back as the item's
            label.
        tasks: ``(dimension, task)`` pairs to capture.
        samples: Draws per task.
        assembler: Builds each request, so the model's notes (or their absence) ride
            in the system prompt exactly as the live loop sends them.
        temperature: Sampling temperature.
        seed: Base sampling seed.

    Raises:
        ValueError: When a task's user message or judge rubric holds a line break.
    """
    for dim, task in tasks:
        fields = {
            "user_message": task.user_message or "",
            "judge_rubric": str(task.params.get("judge_rubric", "")),
        }
        for name, value in fields.items():
            if value.splitlines() not in ([], [value]):
                raise ValueError(
                    f"{dim}/{task.task_id}: {name} holds a line break, which the capture "
                    "line format cannot carry"
                )

    def emit(line: str) -> None:
        print(line, file=out, flush=True)

    emit(f"\n########## {label} ##########")
    for dim, task in tasks:
        emit(f"\n===== [{dim}/{task.task_id}] =====")
        emit(f"USER: {task.user_message}")
        emit(f"RUBRIC: {task.params.get('judge_rubric', '')}")
        for i in range(samples):
            request = build_request(
                task, model=model, temperature=temperature, seed=seed + i, assembler=assembler
            )
            output = await surface.generate(request, think="off")
            body = (output.content or "").strip()
            emit(f"--- reply[{i}] ({len(body)} chars) ---")
            emit(body)


def parse_capture(text: str) -> list[CaptureItem]:
    """Parse capture text into items, in file order.

    Arguments:
        text: The contents of one capture file.

    Returns:
        One item per ``--- reply[n]`` block.
    """
    items: list[CaptureItem] = []
    label = dim = task = user = rubric = ""
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        if m := _LABEL_RE.match(line):
            label = m.group(1)
        elif m := _FIXTURE_RE.match(line):
            dim, task = m.group(1), m.group(2)
        elif line.startswith("USER: "):
            user = line[len("USER: ") :]
        elif line.startswith("RUBRIC: "):
            rubric = line[len("RUBRIC: ") :]
        elif m := _REPLY_RE.match(line):
            sample = int(m.group(1))
            body: list[str] = []
            i += 1
            while i < len(lines) and not _STOP_RE.match(lines[i]):
                body.append(lines[i])
                i += 1
            items.append(
                CaptureItem(
                    label=label,
                    dim=dim,
                    task_id=task,
                    user=user,
                    rubric=rubric,
                    sample=sample,
                    reply="\n".join(body).strip(),
                )
            )
            continue
        i += 1
    return items


def build_blind_set(items: list[CaptureItem]) -> tuple[list[dict], dict[str, dict]]:
    """Shuffle items into a blind grading set and its private key.

    Arguments:
        items: The parsed captures, in the order they were read.

    Returns:
        ``(blind, key)``. ``blind`` is the graders' input, ``{id, user, rubric,
        reply}`` per item with no model identity. ``key`` maps each opaque id
        (``item_000`` ...) to ``{model, dim, task_id, sample}``, where ``model`` is
        the capture label.
    """
    order = list(range(len(items)))
    random.Random(BLIND_SHUFFLE_SEED).shuffle(order)
    blind: list[dict] = []
    key: dict[str, dict] = {}
    for opaque, idx in enumerate(order):
        item = items[idx]
        item_id = f"item_{opaque:03d}"
        blind.append({"id": item_id, "user": item.user, "rubric": item.rubric, "reply": item.reply})
        key[item_id] = {
            "model": item.label,
            "dim": item.dim,
            "task_id": item.task_id,
            "sample": item.sample,
        }
    return blind, key


def load_verdicts(path: Path) -> dict[str, dict]:
    """Read a grader's JSONL verdict file.

    Arguments:
        path: A JSONL file of ``{id, analysis, verdict, score}`` lines. Blank lines
            are skipped.

    Returns:
        Item id to ``{verdict, analysis, score}``.

    Raises:
        ValueError: When a line has no item id, a verdict is not ``PASS`` or
            ``FAIL``, or an id repeats.
    """
    verdicts: dict[str, dict] = {}
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        row = json.loads(line)
        item_id = row.get("id") if isinstance(row, dict) else None
        if not isinstance(item_id, str) or not item_id:
            raise ValueError(f"{path}:{number}: a verdict line has no item id")
        verdict = row.get("verdict")
        if verdict not in _VERDICTS:
            raise ValueError(
                f"{path}:{number}: verdict for {item_id} must be PASS or FAIL, got {verdict!r}"
            )
        if item_id in verdicts:
            raise ValueError(f"{path}:{number}: duplicate verdict for {item_id}")
        verdicts[item_id] = {
            "verdict": verdict,
            "analysis": row.get("analysis", ""),
            "score": row.get("score"),
        }
    return verdicts
