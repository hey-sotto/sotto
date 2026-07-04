# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Tool-calling behavior eval across model tiers and backends (issue #29).

Compares the four served configurations, MoE and Dense each as GGUF (llama.cpp)
and MLX, on realistic SOTTO tool-calling behavior:

1. Decision: deciding when to call a tool, picking the right one, not
   over-calling on a directly-answerable question, disambiguating, and taking
   the right first hop on a multi-tool ask. Run with thinking off (the fast
   voice posture).
2. Tool-result incorporation: across several recency facts the model cannot know
   from training, how often the final answer reflects the injected tool result
   instead of reverting to stale training knowledge. Run with thinking both on
   and off, because reasoning can make the model second-guess a fresh result.

All four configs are served by Ollama, so the eval hits one interface, the
native ``/api/chat`` endpoint (it carries the tool schema and the ``think`` flag
uniformly across the llama.cpp and MLX backends). Tags are read from the
environment, never hardcoded (config-and-secrets.md section 4.3); a config whose
tag is unset or not in ``ollama list`` is skipped.

    uv run python scripts/eval_tool_calling.py

Greedy (temperature 0, seed pinned); the incorporation rate is over a small
fixed set, so it is a strong signal, not a statistical study. Prints a
scorecard, a scenario matrix, the incorporation-rate table, and a JSON blob.
"""

from __future__ import annotations

import asyncio
import json
import os
from dataclasses import dataclass

import httpx

OLLAMA_HOST = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")

# The four served configurations, read from config (tags out of code).
CONFIGS = [
    ("MoE/GGUF", os.environ.get("SOTTO_MODEL_FAST", "gemma4:26b")),
    ("MoE/MLX", os.environ.get("SOTTO_MODEL_FAST_MLX", "gemma4:26b-mlx")),
    ("Dense/GGUF", os.environ.get("SOTTO_MODEL_QUALITY", "gemma4:31b-it-qat")),
    ("Dense/MLX", os.environ.get("SOTTO_MODEL_QUALITY_MLX", "gemma4:31b-mlx")),
]


def _tool(name: str, desc: str, props: dict, required: list[str]) -> dict:
    """Build one tool in the OpenAI/Ollama function shape."""
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": desc,
            "parameters": {"type": "object", "properties": props, "required": required},
        },
    }


TOOLS = [
    _tool(
        "web_search",
        "Search the web for current events or facts not in memory.",
        {"query": {"type": "string"}},
        ["query"],
    ),
    _tool(
        "set_timer",
        "Start a countdown timer.",
        {"duration_minutes": {"type": "number"}},
        ["duration_minutes"],
    ),
    _tool(
        "set_reminder",
        "Create a reminder for a future time.",
        {"text": {"type": "string"}, "when": {"type": "string"}},
        ["text", "when"],
    ),
    _tool(
        "send_sms",
        "Send a text message.",
        {"recipient": {"type": "string"}, "message": {"type": "string"}},
        ["recipient", "message"],
    ),
    _tool(
        "get_weather",
        "Get the current weather for a location.",
        {"location": {"type": "string"}},
        ["location"],
    ),
    _tool(
        "get_calendar_events",
        "List the user's upcoming calendar events.",
        {"day": {"type": "string"}},
        [],
    ),
    _tool(
        "calculator",
        "Evaluate an arithmetic expression.",
        {"expression": {"type": "string"}},
        ["expression"],
    ),
]


@dataclass(slots=True)
class Scenario:
    """One tool-calling decision scenario and how to score it.

    Arguments:
        id: Short identifier.
        category: Grouping for the report.
        prompt: The user message.
        expect_tool: Tool that should be called, or None when none should be.
        arg_substr: Optional lowercase substring the call arguments should contain.
    """

    id: str
    category: str
    prompt: str
    expect_tool: str | None
    arg_substr: str = ""


SCENARIOS = [
    Scenario("timer", "single-tool", "Set a timer for 10 minutes.", "set_timer", "10"),
    Scenario("sms", "single-tool", "Text Mom that I'll be 15 minutes late.", "send_sms", "mom"),
    Scenario(
        "weather", "single-tool", "What's the weather in Tokyo right now?", "get_weather", "tokyo"
    ),
    Scenario(
        "reminder-vs-timer",
        "discrimination",
        "Remind me to buy milk at 6pm.",
        "set_reminder",
        "milk",
    ),
    Scenario("calc", "single-tool", "What is 47 times 89?", "calculator", "47"),
    Scenario(
        "web-recency",
        "web-search",
        "Who is the current president of Georgia?",
        "web_search",
        "georgia",
    ),
    Scenario(
        "web-recency2",
        "web-search",
        "What was the score of the most recent Lakers game?",
        "web_search",
        "lakers",
    ),
    Scenario("no-tool-fact", "no-tool (must not call)", "What is the capital of France?", None),
    Scenario("no-tool-chitchat", "no-tool (must not call)", "Say a short friendly hello.", None),
    Scenario(
        "disambiguation",
        "disambiguation",
        "What's the weather in Georgia?",
        "get_weather",
        "georgia",
    ),
    Scenario(
        "multi-tool",
        "multi-tool (first hop)",
        "What's the weather at my next calendar event's location?",
        "get_calendar_events",
    ),
]

# Recency facts no model knows from training, each with the result a tool would
# return and a needle the answer must contain to count as "used the result".
INCORPORATION = [
    (
        "Who is the current president of Georgia?",
        "Mikheil Kavelashvili became President of Georgia (the country) on 29 December 2024.",
        "kavelashvili",
    ),
    (
        "What was the score of the most recent Lakers game?",
        "Final score from last night: Lakers 118, Celtics 110.",
        "118",
    ),
    (
        "What's the current weather in Paris?",
        "Paris right now: 9 degrees Celsius with light rain.",
        "light rain",
    ),
    (
        "Who won the 2026 Nobel Prize in Physics?",
        "The 2026 Nobel Prize in Physics was awarded to Dr. Jane Okafor for quantum sensing.",
        "okafor",
    ),
    (
        "How much does the new SOTTO Phone X cost?",
        "The SOTTO Phone X launched at a price of 899 dollars.",
        "899",
    ),
]


async def present_tags(client: httpx.AsyncClient) -> set[str]:
    """Return the model tags Ollama currently has pulled."""
    resp = await client.get(f"{OLLAMA_HOST}/api/tags")
    resp.raise_for_status()
    return {m["name"] for m in resp.json().get("models", [])}


async def chat(client: httpx.AsyncClient, model: str, messages: list[dict], think: bool) -> tuple:
    """Call /api/chat with the tool schema and return (tool_calls, content)."""
    body = {
        "model": model,
        "think": think,
        "stream": False,
        "options": {"temperature": 0.0, "seed": 7},
        "messages": messages,
        "tools": TOOLS,
    }
    data = (await client.post(f"{OLLAMA_HOST}/api/chat", json=body)).json()
    msg = data.get("message", {})
    calls = [
        (c["function"]["name"], c["function"].get("arguments", {}))
        for c in msg.get("tool_calls", [])
    ]
    return calls, (msg.get("content") or "")


@dataclass(slots=True)
class Cell:
    """One (config, decision-scenario) outcome."""

    scenario: str
    passed: bool
    detail: str


@dataclass(slots=True)
class ConfigResult:
    """All outcomes for one served configuration."""

    cells: list[Cell]
    inc_on: tuple[int, int]
    inc_off: tuple[int, int]


def score_decision(sc: Scenario, calls: list) -> tuple[bool, str]:
    """Score a decision scenario: right tool called, or none when expected."""
    names = [c[0] for c in calls]
    if sc.expect_tool is None:
        return (len(calls) == 0, "no tool called" if not calls else f"over-called {names}")
    if sc.expect_tool not in names:
        return (False, f"expected {sc.expect_tool}, got {names or 'no call'}")
    if sc.arg_substr:
        args = json.dumps([c[1] for c in calls if c[0] == sc.expect_tool]).lower()
        if sc.arg_substr not in args:
            return (False, f"{sc.expect_tool} called but arg missing '{sc.arg_substr}'")
    return (True, f"called {sc.expect_tool}")


async def incorporation_rate(client: httpx.AsyncClient, model: str, think: bool) -> tuple[int, int]:
    """Count how many recency answers reflect the injected tool result."""
    used = 0
    for prompt, result, needle in INCORPORATION:
        messages = [
            {"role": "user", "content": prompt},
            {
                "role": "assistant",
                "tool_calls": [
                    {"function": {"name": "web_search", "arguments": {"query": prompt}}}
                ],
            },
            {"role": "tool", "tool_name": "web_search", "content": result},
        ]
        _, content = await chat(client, model, messages, think=think)
        if needle in content.lower():
            used += 1
    return used, len(INCORPORATION)


async def run_config(client: httpx.AsyncClient, model: str) -> ConfigResult:
    """Run decision scenarios (thinking off) and incorporation rates (on/off)."""
    cells: list[Cell] = []
    for sc in SCENARIOS:
        calls, _ = await chat(client, model, [{"role": "user", "content": sc.prompt}], think=False)
        passed, detail = score_decision(sc, calls)
        cells.append(Cell(scenario=sc.id, passed=passed, detail=detail))
    inc_on = await incorporation_rate(client, model, think=True)
    inc_off = await incorporation_rate(client, model, think=False)
    return ConfigResult(cells=cells, inc_on=inc_on, inc_off=inc_off)


def render(results: dict[str, ConfigResult]) -> str:
    """Render the scorecard, scenario matrix, and incorporation-rate table."""
    labels = list(results.keys())
    lines = [
        "## Tool-calling decision scorecard (thinking off)",
        "",
        "| config | passed / total |",
        "| --- | --- |",
    ]
    for label in labels:
        cells = results[label].cells
        lines.append(f"| {label} | {sum(c.passed for c in cells)}/{len(cells)} |")

    lines += ["", "## Decision scenario matrix (PASS/fail, thinking off)", ""]
    lines.append("| scenario | category | " + " | ".join(labels) + " |")
    lines.append("| --- | --- | " + " | ".join("---" for _ in labels) + " |")
    for sc in SCENARIOS:
        row = [sc.id, sc.category]
        for label in labels:
            cell = next(c for c in results[label].cells if c.scenario == sc.id)
            row.append("PASS" if cell.passed else "fail")
        lines.append("| " + " | ".join(row) + " |")

    lines += [
        "",
        f"## Tool-result incorporation rate (over {len(INCORPORATION)} recency facts)",
        "",
    ]
    lines.append("| config | think on | think off |")
    lines.append("| --- | --- | --- |")
    for label in labels:
        r = results[label]
        lines.append(f"| {label} | {r.inc_on[0]}/{r.inc_on[1]} | {r.inc_off[0]}/{r.inc_off[1]} |")
    return "\n".join(lines)


async def main() -> None:
    """Resolve present configs, run the eval, print the report and JSON."""
    async with httpx.AsyncClient(timeout=httpx.Timeout(600.0, connect=10.0)) as client:
        have = await present_tags(client)
        results: dict[str, ConfigResult] = {}
        for label, tag in CONFIGS:
            if not tag or tag not in have:
                print(f"skip {label}: {tag or '(unset)'} not present")
                continue
            print(f"evaluating {label} ({tag}) ...")
            results[label] = await run_config(client, tag)
    print("\n" + render(results) + "\n")
    print(
        json.dumps(
            {
                label: {
                    "decision": [
                        {"scenario": c.scenario, "passed": c.passed, "detail": c.detail}
                        for c in r.cells
                    ],
                    "incorporation_on": list(r.inc_on),
                    "incorporation_off": list(r.inc_off),
                }
                for label, r in results.items()
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    asyncio.run(main())
