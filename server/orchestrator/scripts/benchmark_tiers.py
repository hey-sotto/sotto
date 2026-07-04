# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Latency and memory benchmark per model tier and backend (issue #29).

Drives each served tier through the spec backend ``OllamaModelClient``
(docs/specs/agent-loop.md section 4.1) over a fixed, seed-pinned prompt set and
records, per (tier, backend): time-to-first-token, tokens per second, total wall
time, and peak unified-memory footprint. Backend is a benchmark axis, not a tier
property: on Apple Silicon Ollama silently picks llama.cpp for GGUF tags and the
MLX engine for MLX safetensors tags, so the script also records which backend
actually served each run.

Model tags are read from the environment, never hardcoded (config-and-secrets.md
section 4.3):

- fast tier:    ``SOTTO_MODEL_FAST`` (GGUF), ``SOTTO_MODEL_FAST_MLX`` (MLX)
- quality tier: ``SOTTO_MODEL_QUALITY`` (GGUF), ``SOTTO_MODEL_QUALITY_MLX`` (MLX)
- edge tier:    ``SOTTO_MODEL_EDGE`` (GGUF, cross-reference only)

A target whose env var is empty, or whose tag is not present in ``ollama list``,
is skipped, so the script is re-runnable as builds become available. Run it from
the orchestrator package so the backend import resolves:

    uv run python scripts/benchmark_tiers.py

It prints a Markdown results table and a JSON blob to stdout; paste the numbers
into docs/benchmarks/model-tiers.md. It uses only the orchestrator's own
dependencies (no MLX or HuggingFace overlay); the standalone mlx-lm cross-check
is a separate manual step documented in the results file.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import statistics
import subprocess
import time
from dataclasses import dataclass, field

import httpx

from orchestrator.model.backends.ollama import OllamaModelClient
from orchestrator.model.types import Completed, ModelMessage, ModelRequest, TextDelta

OLLAMA_HOST = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")
OLLAMA_LOG = "/opt/homebrew/var/log/ollama.log"

# 400ms LLM time-to-first-token, the design budget (docs/index.html section 05,
# agent-loop.md section 5). The fast tier is judged against it per backend.
TTFT_BUDGET_S = 0.400

SEED = 7
# Enough headroom that Gemma 4 finishes reasoning and emits real content (a 60
# token cap is spent entirely on reasoning, so content never appears). Decode
# throughput is steady-state, so the cap does not bias tok/s.
MAX_TOKENS = 256
TIMED_RUNS = 3

# Fixed, SOTTO-style prompt set. Short, action-flavored, no tools, so a turn is a
# clean single completion. Kept stable so reruns are comparable.
PROMPTS = [
    "Set a timer for 10 minutes. Reply in one short sentence.",
    "In one short sentence, what is the capital of France?",
    "Summarize in one sentence why the sky is blue.",
]


@dataclass(slots=True)
class Target:
    """One benchmark target: a tier served by a specific backend.

    Arguments:
        tier: Logical tier name (fast, quality, edge).
        backend: Intended backend label (gguf or mlx).
        env: Environment variable holding the Ollama tag.
        default: Default tag when the variable is unset (empty means skip).
    """

    tier: str
    backend: str
    env: str
    default: str = ""

    @property
    def tag(self) -> str:
        """Resolve the configured Ollama tag from the environment."""
        return os.environ.get(self.env, self.default).strip()


TARGETS = [
    Target("fast", "gguf", "SOTTO_MODEL_FAST", "gemma4:26b"),
    Target("fast", "mlx", "SOTTO_MODEL_FAST_MLX", ""),
    Target("quality", "gguf", "SOTTO_MODEL_QUALITY", "gemma4:31b-it-qat"),
    Target("quality", "mlx", "SOTTO_MODEL_QUALITY_MLX", ""),
    Target("edge", "gguf", "SOTTO_MODEL_EDGE", "gemma4:e4b"),
]


@dataclass(slots=True)
class RunMetric:
    """Per-run timings from one completion."""

    ttft_content_s: float
    wall_s: float
    completion_tokens: int


@dataclass(slots=True)
class Result:
    """Aggregated benchmark result for one target."""

    tier: str
    backend: str
    tag: str
    runs: list[RunMetric] = field(default_factory=list)
    ttft_any_s: float = 0.0
    ttft_nothink_s: float = 0.0
    peak_mem_gb: float = 0.0
    served_backend: str = "unknown"
    backend_evidence: str = ""

    @property
    def ttft_content_median(self) -> float:
        return statistics.median(r.ttft_content_s for r in self.runs)

    @property
    def completion_tokens_median(self) -> float:
        return statistics.median(r.completion_tokens for r in self.runs)

    @property
    def wall_median(self) -> float:
        return statistics.median(r.wall_s for r in self.runs)

    @property
    def decode_tps(self) -> float:
        """Steady-state decode tokens per second.

        Tokens generated (reasoning and content alike, from the usage chunk)
        over the time from the first streamed token to the end. Measured from
        the first token rather than the first content delta, since with Gemma 4
        reasoning on, content arrives only after many reasoning tokens.
        """
        gen = self.wall_median - self.ttft_any_s
        return self.completion_tokens_median / gen if gen > 0 else 0.0


async def present_tags(client: httpx.AsyncClient) -> set[str]:
    """Return the set of model tags Ollama currently has pulled."""
    resp = await client.get(f"{OLLAMA_HOST}/api/tags")
    resp.raise_for_status()
    return {m["name"] for m in resp.json().get("models", [])}


async def peak_memory_gb(client: httpx.AsyncClient, tag: str) -> float:
    """Return the resident size of a loaded model in GB via /api/ps, or 0.0."""
    resp = await client.get(f"{OLLAMA_HOST}/api/ps")
    resp.raise_for_status()
    for model in resp.json().get("models", []):
        if model.get("name") == tag or model.get("model") == tag:
            return round(model.get("size", 0) / 1_000_000_000, 1)
    return 0.0


def _log_line_count() -> int:
    """Current line count of the Ollama server log, or 0 if unreadable."""
    try:
        with open(OLLAMA_LOG, encoding="utf-8", errors="ignore") as fh:
            return sum(1 for _ in fh)
    except OSError:
        return 0


def _backend_since(start_line: int) -> tuple[str, str]:
    """Classify the serving backend from log lines added since ``start_line``.

    Correlating to a single model load (rather than grepping the whole log tail)
    is essential: with GGUF and MLX models interleaved, a stale ``mlx`` line in
    the tail would mislabel a llama.cpp load. The caller forces a fresh load of
    one model and passes the line count captured just before it, so only that
    model's load lines are examined. This is the silent-fallback check from the
    handoff: a GGUF tag that reported MLX, or vice versa, would surface here.

    Arguments:
        start_line: Log line count captured immediately before the model loaded.

    Returns:
        A ``(backend, evidence)`` pair; backend is ``MLX``, ``llama.cpp``, or
        ``unknown``.
    """
    try:
        with open(OLLAMA_LOG, encoding="utf-8", errors="ignore") as fh:
            new = "".join(fh.readlines()[start_line:]).lower()
    except OSError:
        new = ""
    if "mlx engine initialized" in new:
        return "MLX", "ollama.log: MLX engine initialized"
    if any(s in new for s in ("llama_model_load", "starting llama", "ggml_metal", "load_tensors")):
        return "llama.cpp", "ollama.log: llama.cpp load"
    return "unknown", ""


def _unload(tag: str) -> None:
    """Unload a model so the next call cold-loads it and logs its engine line."""
    with contextlib.suppress(subprocess.SubprocessError, OSError):
        subprocess.run(["ollama", "stop", tag], capture_output=True, text=True, timeout=30)


def _request(tag: str, prompt: str) -> ModelRequest:
    """Build a fixed, seed-pinned, no-tool request for one prompt."""
    return ModelRequest(
        model=tag,
        messages=[ModelMessage(role="user", content=prompt)],
        tools=[],
        temperature=0.0,
        max_tokens=MAX_TOKENS,
        seed=SEED,
    )


async def timed_run(client: OllamaModelClient, tag: str, prompt: str) -> RunMetric:
    """Run one completion, timing TTFT (first content token) and decode speed."""
    start = time.perf_counter()
    first_content: float | None = None
    completion_tokens = 0
    async for event in client.stream(_request(tag, prompt)):
        if isinstance(event, TextDelta) and first_content is None:
            first_content = time.perf_counter()
        elif isinstance(event, Completed):
            completion_tokens = event.usage.completion_tokens
    end = time.perf_counter()
    ttft = (first_content or end) - start
    return RunMetric(ttft_content_s=ttft, wall_s=end - start, completion_tokens=completion_tokens)


async def ttft_any_token(client: httpx.AsyncClient, tag: str, prompt: str) -> float:
    """Time to the first streamed chunk carrying any token (reasoning or content).

    Gemma 4 streams reasoning tokens before visible content, so the OpenAI
    "time to first token" budget is met long before ``OllamaModelClient`` yields
    its first ``TextDelta``. This raw probe captures that first-token instant so
    the 400ms budget can be read both ways in the results doc.
    """
    body = {
        "model": tag,
        "messages": [{"role": "user", "content": prompt}],
        "stream": True,
        "temperature": 0.0,
        "max_tokens": MAX_TOKENS,
        "seed": SEED,
    }
    start = time.perf_counter()
    async with client.stream("POST", f"{OLLAMA_HOST}/v1/chat/completions", json=body) as resp:
        async for line in resp.aiter_lines():
            if not line.startswith("data:"):
                continue
            payload = line[len("data:") :].strip()
            if payload == "[DONE]":
                break
            delta = (json.loads(payload).get("choices") or [{}])[0].get("delta") or {}
            if delta.get("content") or delta.get("reasoning"):
                return time.perf_counter() - start
    return time.perf_counter() - start


async def ttft_nothink(client: httpx.AsyncClient, tag: str, prompt: str) -> float:
    """Time to the first content token with reasoning disabled (``think: false``).

    Gemma 4 reasons for hundreds of tokens before answering, so the OpenAI path
    (thinking on) only surfaces content seconds in. For a fast voice turn the
    loop wants thinking off so the first spoken token is the first generated one.
    This probe uses Ollama's native ``/api/chat`` ``think`` flag, which applies
    regardless of the serving backend, to record that voice-relevant TTFT.
    """
    body = {
        "model": tag,
        "think": False,
        "stream": True,
        "options": {"num_predict": MAX_TOKENS, "temperature": 0.0, "seed": SEED},
        "messages": [{"role": "user", "content": prompt}],
    }
    start = time.perf_counter()
    async with client.stream("POST", f"{OLLAMA_HOST}/api/chat", json=body) as resp:
        async for line in resp.aiter_lines():
            if not line.strip():
                continue
            chunk = json.loads(line)
            if chunk.get("message", {}).get("content"):
                return time.perf_counter() - start
            if chunk.get("done"):
                break
    return time.perf_counter() - start


async def benchmark(target: Target) -> Result | None:
    """Warm, measure memory and backend, then run the timed suite for a target."""
    result = Result(tier=target.tier, backend=target.backend, tag=target.tag)
    timeout = httpx.Timeout(600.0, connect=10.0)
    async with (
        httpx.AsyncClient(timeout=timeout) as probe,
        OllamaModelClient(base_url=OLLAMA_HOST) as client,
    ):
        # Unload first so the warmup is a fresh cold load that emits the engine
        # line; capturing the log position around it identifies the real backend
        # for THIS model (a stale tail line would mislabel interleaved loads).
        _unload(target.tag)
        log_start = _log_line_count()
        await timed_run(client, target.tag, PROMPTS[0])  # warmup = cold load
        result.served_backend, result.backend_evidence = _backend_since(log_start)
        result.peak_mem_gb = await peak_memory_gb(probe, target.tag)
        result.ttft_any_s = await ttft_any_token(probe, target.tag, PROMPTS[0])
        result.ttft_nothink_s = await ttft_nothink(probe, target.tag, PROMPTS[0])
        for i in range(TIMED_RUNS):
            result.runs.append(await timed_run(client, target.tag, PROMPTS[i % len(PROMPTS)]))
    return result


def render(results: list[Result]) -> str:
    """Render the results as a Markdown table plus the pass/fail verdict."""
    lines = [
        "| tier | backend (served) | tag | TTFT no-think (s) | TTFT content think-on (s) "
        "| TTFT first-token (s) | decode tok/s | peak mem (GB) |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for r in results:
        lines.append(
            f"| {r.tier} | {r.backend} ({r.served_backend}) | `{r.tag}` "
            f"| {r.ttft_nothink_s:.3f} | {r.ttft_content_median:.3f} | {r.ttft_any_s:.3f} "
            f"| {r.decode_tps:.1f} | {r.peak_mem_gb:.1f} |"
        )
    lines.append("")
    # The voice-relevant budget check is first content token with thinking off.
    for r in results:
        if r.tier != "fast":
            continue
        ok = r.ttft_nothink_s <= TTFT_BUDGET_S
        lines.append(
            f"- fast/{r.backend} ({r.served_backend}): thinking-off first-content "
            f"{r.ttft_nothink_s * 1000:.0f}ms vs {TTFT_BUDGET_S * 1000:.0f}ms budget -> "
            f"{'PASS' if ok else 'FAIL'}; thinking-on first-content "
            f"{r.ttft_content_median * 1000:.0f}ms (reasoning runs first)"
        )
    return "\n".join(lines)


async def main() -> None:
    """Resolve present targets, benchmark each, and print the table and JSON."""
    async with httpx.AsyncClient(timeout=httpx.Timeout(30.0)) as probe:
        have = await present_tags(probe)
    results: list[Result] = []
    for target in TARGETS:
        if not target.tag:
            print(f"skip {target.tier}/{target.backend}: {target.env} unset")
            continue
        if target.tag not in have:
            print(f"skip {target.tier}/{target.backend}: {target.tag} not in ollama list")
            continue
        print(f"benchmarking {target.tier}/{target.backend} ({target.tag}) ...")
        results.append(await benchmark(target))
    print("\n" + render(results) + "\n")
    print(
        json.dumps(
            [
                {
                    "tier": r.tier,
                    "backend": r.backend,
                    "served_backend": r.served_backend,
                    "tag": r.tag,
                    "ttft_nothink_s": round(r.ttft_nothink_s, 4),
                    "ttft_content_s": round(r.ttft_content_median, 4),
                    "ttft_first_token_s": round(r.ttft_any_s, 4),
                    "decode_tps": round(r.decode_tps, 1),
                    "completion_tokens": round(r.completion_tokens_median),
                    "wall_s": round(r.wall_median, 3),
                    "peak_mem_gb": r.peak_mem_gb,
                    "backend_evidence": r.backend_evidence,
                }
                for r in results
            ],
            indent=2,
        )
    )


if __name__ == "__main__":
    asyncio.run(main())
