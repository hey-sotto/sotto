# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 SOTTO contributors

"""Frozen result and task types for the evaluation suite.

These types are the contract between the eval harness, the scorers, and the
report renderer. They are intentionally simple dataclasses with fixed field
names and shapes so downstream modules can depend on them without churn.
"""

from dataclasses import dataclass, field
from typing import Literal

ModelTier = Literal["fast", "quality", "edge"]
# "off"/"on" are the uniform binary the main matrix uses (Ollama's native think flag).
# The graded levels are for a thinking-effort sweep against models that expose them
# (for example Muse Glimmer's low/medium/high/xhigh); a model that only supports the
# boolean flag will simply return the same result across the graded levels, which the
# sweep reports as a flat curve.
ThinkMode = Literal["off", "on", "low", "medium", "high", "xhigh"]
Channel = Literal["text", "voice"]
# The kind of ask a task represents, so a thinking-effort sweep can report which
# reasoning budget suits which request shape: a reflexive answer (input -> output),
# a single tool action (input -> one tool -> output), an agentic chain
# (input -> plan -> tools -> synthesize), or a deep-reasoning ask (research, plan,
# reason to an answer) where the user accepts a wait.
RequestType = Literal["reflexive", "single_tool", "agentic", "deep_reasoning"]


@dataclass(frozen=True, slots=True)
class CellKey:
    """Identifies one evaluation cell: a task run under one tier/think mode.

    Arguments:
        dimension: The evaluation dimension the task belongs to.
        task_id: The task's identifier within its dimension.
        tier: The model tier the cell was run under.
        think: Whether reasoning ("thinking") was on or off for the cell.
    """

    dimension: str
    task_id: str
    tier: ModelTier
    think: ThinkMode


@dataclass(frozen=True, slots=True)
class LatencySample:
    """One turn's latency measurements, in milliseconds.

    Arguments:
        first_token_ms: Time to the first token of any kind (content or
            reasoning).
        first_content_ms: Time to the first content (non-reasoning) token.
        reasoning_onset_ms: Time to the first reasoning token, when thinking
            is on. None when thinking is off.
        first_closed_sentence_ms: Time to the first complete sentence.
        first_tool_call_ms: Time to the first tool call, when one occurs.
        total_wall_ms: Total wall-clock time for the turn.
        tokens_per_sec: Overall token throughput for the turn.
    """

    first_token_ms: float | None = None
    first_content_ms: float | None = None
    reasoning_onset_ms: float | None = None
    first_closed_sentence_ms: float | None = None
    first_tool_call_ms: float | None = None
    total_wall_ms: float | None = None
    tokens_per_sec: float | None = None

    @property
    def reasoning_onset_tax_ms(self) -> float | None:
        """The extra time content pays for reasoning ahead of it.

        Returns:
            first_content_ms minus reasoning_onset_ms, floored at zero, or
            None when either measurement is missing (for example when
            thinking is off).
        """
        if self.first_content_ms is None or self.reasoning_onset_ms is None:
            return None
        return max(0.0, self.first_content_ms - self.reasoning_onset_ms)


@dataclass(frozen=True, slots=True)
class JudgeVerdict:
    """An LLM judge's grading of one reply against a rubric (#379 v2).

    Arguments:
        passed: Whether the judge deemed the reply acceptable against the rubric.
        score: A 0.0 to 1.0 quality score the judge assigned.
        rationale: The judge's one-line explanation.
        judge_model: The tag of the model that graded, for provenance. This must
            not be the model under test (self-preference bias, #379 section 3.5).
    """

    passed: bool
    score: float
    rationale: str
    judge_model: str


@dataclass(slots=True)
class Draw:
    """One sampled attempt at a task.

    Arguments:
        passed: Whether the scorer judged this draw a pass. For a judged task this
            is the combined verdict: the deterministic gate AND the judge.
        detail: A short human-readable explanation of the scorer's verdict.
        content: The model's rendered text content for the draw.
        tool_calls: The tool calls the model made during the draw.
        latency: The latency sample recorded for the draw, if any.
        unstable_marker: A note recorded when the draw's result looked
            unstable (for example a flaky score near a threshold).
        judge: The LLM judge's verdict on this draw, when the task is judge-scored
            and the deterministic gate passed, else None. Kept separately from
            ``passed`` so the judge half can be reported on its own axis.
    """

    passed: bool
    detail: str = ""
    content: str = ""
    tool_calls: list[dict] = field(default_factory=list)
    latency: LatencySample | None = None
    unstable_marker: str = ""
    judge: JudgeVerdict | None = None


@dataclass(frozen=True, slots=True)
class SampleStats:
    """Aggregate pass statistics over a task's draws.

    Arguments:
        n: The number of draws sampled.
        passes: The number of draws that passed.
        rate: The observed pass rate (passes / n).
        ci_low: The lower bound of the confidence interval on the rate.
        ci_high: The upper bound of the confidence interval on the rate.
        unstable: Whether the result is flagged as statistically unstable.
    """

    n: int
    passes: int
    rate: float
    ci_low: float
    ci_high: float
    unstable: bool


@dataclass(slots=True)
class TaskResult:
    """The full result of running one task under one tier/think mode.

    Arguments:
        dimension: The evaluation dimension the task belongs to.
        task_id: The task's identifier within its dimension.
        tier: The model tier the task was run under.
        think: Whether reasoning was on or off for the run.
        stats: The aggregate pass statistics across draws.
        latency_p50: The median latency sample across draws, if latency was
            measured.
        judged: Whether an LLM judge graded this task's draws. Recorded on the
            result (not derived from ``draws``) so the report can mark a judged
            task even in a normal run, where draws are not retained.
        draws: The individual sampled draws.
    """

    dimension: str
    task_id: str
    tier: ModelTier
    think: ThinkMode
    stats: SampleStats
    latency_p50: LatencySample | None
    judged: bool = False
    request_type: RequestType = "reflexive"
    draws: list[Draw] = field(default_factory=list)


@dataclass(slots=True)
class DimensionResult:
    """All task results for one evaluation dimension.

    Arguments:
        dimension: The evaluation dimension's name.
        tasks: The task results belonging to this dimension.
    """

    dimension: str
    tasks: list[TaskResult]


@dataclass(slots=True)
class Verdict:
    """One gating verdict computed from the report's results.

    Arguments:
        name: The verdict's identifier.
        fired: Whether the verdict's condition was evaluated at all.
        passed: Whether the verdict passed, or None when it did not fire.
        rationale: A short human-readable explanation of the verdict.
    """

    name: str
    fired: bool
    passed: bool | None
    rationale: str


@dataclass(slots=True)
class EvalReport:
    """The top-level output of a full evaluation run.

    Arguments:
        suite_version: The version of the eval suite that produced the
            report.
        model_tag: The model tag under test.
        role_under_test: The single tier under test, or None when the run
            covers multiple tiers.
        tiers_run: The tiers actually exercised by the run.
        think_modes: The think modes actually exercised by the run.
        host_label: A label identifying the host the run executed on.
        generated_at: An ISO-8601 timestamp of when the report was
            generated.
        dimensions: The per-dimension results.
        verdicts: The gating verdicts computed from the results.
        latency_authoritative: Whether the recorded latencies are
            authoritative (measured on dedicated hardware) rather than
            informational.
        notes: Free-form notes about the run.
        prompt_notes_used: Whether the model's prompt notes were in the system
            prompt for this run (see ``orchestrator.prompt_notes``).
        prompt_notes_sha256: The SHA-256 of the notes text that was used, or None
            for an untuned run. Named ``prompt_notes_*`` because ``notes`` above
            already means free-form run notes.
    """

    suite_version: str
    model_tag: str
    role_under_test: ModelTier | None
    tiers_run: list[ModelTier]
    think_modes: list[ThinkMode]
    host_label: str
    generated_at: str
    dimensions: list[DimensionResult]
    verdicts: list[Verdict]
    latency_authoritative: bool
    judge_model: str | None = None
    notes: list[str] = field(default_factory=list)
    prompt_notes_used: bool = False
    prompt_notes_sha256: str | None = None


@dataclass(frozen=True, slots=True)
class EvalTask:
    """One task definition to be run against the model under test.

    Arguments:
        dimension: The evaluation dimension the task belongs to.
        task_id: The task's identifier within its dimension.
        channel: Whether the task is exercised over the text or voice
            channel.
        user_message: The user's turn content.
        enabled_tools: Tool names to enable for the turn.
        disabled_tools: Tool names to explicitly disable for the turn.
        memories: Memory strings to seed before the turn.
        project_instructions: Project instructions to seed before the turn,
            if any.
        scorer: The name of the scorer used to judge draws of this task.
        params: Extra scorer-specific parameters.
        seeded_history: Prior turns to seed into the conversation before the
            task's turn.
        request_type: The kind of ask this task represents, so a thinking-effort
            sweep can group results by request shape (reflexive / single_tool /
            agentic / deep_reasoning). Defaults to reflexive.
        think_sensitive: Whether the task's outcome is sensitive to the
            think mode (used to decide whether to run it under both modes).
    """

    dimension: str
    task_id: str
    channel: Channel
    user_message: str
    enabled_tools: tuple[str, ...] = ()
    disabled_tools: tuple[str, ...] = ()
    memories: tuple[str, ...] = ()
    project_instructions: str | None = None
    scorer: str = ""
    params: dict = field(default_factory=dict)
    seeded_history: tuple[dict, ...] = ()
    request_type: RequestType = "reflexive"
    think_sensitive: bool = True
