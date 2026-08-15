# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Load a versioned task-set fixture into EvalTask objects (#379)."""

from __future__ import annotations

import json
from importlib import resources

from ..tools import _REGISTRY_BY_NAME
from .types import EvalTask


def _to_task(
    dimension: str, raw: dict, *, validate_tools: bool, request_type_default: str = "reflexive"
) -> EvalTask:
    """Build one EvalTask from its raw fixture record.

    Arguments:
        dimension: The evaluation dimension the task belongs to.
        raw: The task's raw fixture data.
        validate_tools: Whether to reject a task referencing an unknown tool.

    Returns:
        The parsed EvalTask.

    Raises:
        ValueError: If validate_tools is set and the task references a tool
            not present in the live tool registry.
    """
    tools = tuple(raw.get("enabled_tools", ())) + tuple(raw.get("disabled_tools", ()))
    if validate_tools:
        for name in tools:
            if name not in _REGISTRY_BY_NAME:
                raise ValueError(f"task {raw.get('task_id')} references unknown tool {name}")
    return EvalTask(
        dimension=dimension,
        task_id=raw["task_id"],
        channel=raw.get("channel", "text"),
        user_message=raw["user_message"],
        enabled_tools=tuple(raw.get("enabled_tools", ())),
        disabled_tools=tuple(raw.get("disabled_tools", ())),
        memories=tuple(raw.get("memories", ())),
        project_instructions=raw.get("project_instructions"),
        scorer=raw.get("scorer", ""),
        params=raw.get("params", {}),
        seeded_history=tuple(raw.get("seeded_history", ())),
        request_type=raw.get("request_type", request_type_default),
        think_sensitive=raw.get("think_sensitive", True),
    )


def load_taskset(
    suite_version: str,
    dimension: str,
    *,
    validate_tools: bool = True,
    _override: list[dict] | None = None,
) -> list[EvalTask]:
    """Load a dimension's task-set fixture into EvalTask objects.

    Arguments:
        suite_version: The task-set version directory to load from (for
            example "v1").
        dimension: The evaluation dimension whose fixture file to load.
        validate_tools: Whether to reject a task that references a tool name
            absent from the live tool registry.
        _override: A list of raw task records to use instead of reading the
            fixture file, for testing.

    Returns:
        The dimension's tasks as EvalTask objects.

    Raises:
        ValueError: If validate_tools is set and a task references an
            unknown tool.
    """
    if _override is not None:
        return [_to_task(dimension, raw, validate_tools=validate_tools) for raw in _override]
    path = resources.files("orchestrator.eval.tasksets").joinpath(
        suite_version, f"{dimension}.json"
    )
    data = json.loads(path.read_text())
    # A file-level request_type tags every task in the dimension (a whole tool
    # dimension is single_tool, say); an individual task can still override it.
    default_type = data.get("request_type", "reflexive")
    return [
        _to_task(
            data["dimension"],
            raw,
            validate_tools=validate_tools,
            request_type_default=default_type,
        )
        for raw in data["tasks"]
    ]
