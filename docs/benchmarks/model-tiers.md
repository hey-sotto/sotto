> Historical record. Sotto runs one model since #418; the tier routing measured here was removed, and the scripts that produced these numbers were deleted with it.

# Model tier and backend benchmarks (issue #29)

Measured latency, throughput, memory, and tool-calling behavior for the served
model tiers on the real Sotto host, across both serving backends. Backend is a
benchmark axis, not a tier property: on Apple Silicon Ollama serves GGUF tags
with llama.cpp and MLX-format tags (`*-mlx`) with the MLX engine.

Reproduce with the committed harnesses (they read tags from config, never
hardcoded):

```bash
cd server/orchestrator
SOTTO_MODEL_FAST_MLX=gemma4:26b-mlx SOTTO_MODEL_QUALITY_MLX=gemma4:31b-mlx \
  uv run python scripts/benchmark_tiers.py     # latency / throughput / memory
SOTTO_MODEL_FAST_MLX=gemma4:26b-mlx SOTTO_MODEL_QUALITY_MLX=gemma4:31b-mlx \
  uv run python scripts/eval_tool_calling.py   # tool-calling behavior
```

## Setup

- Host: Mac mini M4 Pro, 48GB unified memory, macOS. Ollama v0.30.11, native
  (Metal), reached at `http://127.0.0.1:11434` (direct, not through any proxy).
- Method: each model driven through `OllamaModelClient` (the spec backend,
  agent-loop.md 4.1) over a fixed seed-pinned prompt set, warmup then 3 timed
  runs, temperature 0. TTFT is reported three ways because Gemma 4 emits
  reasoning tokens before visible content (see below). `decode tok/s` is tokens
  from the usage chunk over the time from the first streamed token to the end.
- Backend verification: each model is unloaded then cold-loaded, and the
  `ollama.log` lines from that load are read. `gemma4:26b` / `gemma4:31b-it-qat`
  / `gemma4:e4b` log a llama.cpp load; `gemma4:26b-mlx` / `gemma4:31b-mlx` log
  `MLX engine initialized` (MLX 0.31.2, device=gpu). No silent fallback observed.
- MLX builds are Ollama's native `*-mlx` registry tags (`ollama pull
  gemma4:26b-mlx`), not `ollama create --experimental` from mlx-community
  safetensors. The latter imports but fails at load for the MoE tier
  (`missing MoE expert weights`); the native tags serve MoE correctly.

## Results (tier x backend)

| tier | backend | tag | TTFT no-think | TTFT first-token | TTFT content (think on) | decode tok/s | peak mem |
| --- | --- | --- | --- | --- | --- | --- | --- |
| fast (26B MoE) | llama.cpp | `gemma4:26b` | 0.45s | 0.36s | 5.6s | 38 | 17.3GB |
| fast (26B MoE) | MLX | `gemma4:26b-mlx` | 0.19s | 0.12s | 4.0s | 66 | 16.4GB |
| quality (31B Dense) | llama.cpp | `gemma4:31b-it-qat` | 1.00s | 0.91s | 15.5s | 11.8 | 19.1GB |
| quality (31B Dense) | MLX | `gemma4:31b-mlx` | 0.67s | 0.53s | 20.2s | 11.8 | 20.1GB |
| edge (E4B, cross-ref) | llama.cpp | `gemma4:e4b` | 0.37s | 0.39s | 5.7s | 48 | 9.7GB |

Single greedy samples; treat as indicative, not a statistical study. TTFT on the
larger Dense tier showed meaningful run-to-run variance under memory pressure
(an earlier run measured `gemma4:31b-mlx` TTFT at 2.8s); the fast-tier ordering
was stable across runs.

### The 400ms TTFT budget (design section 05)

The budget is "LLM time to first token". Gemma 4 reasons for hundreds of tokens
before any visible content, so there are two readings:

- **First token (any, reasoning included):** all tiers are well under 400ms.
- **First content token, thinking on:** 4 to 20 seconds (reasoning runs first),
  far over budget. Voice cannot wait through silent reasoning.
- **First content token, thinking off** (`think: false`, the voice-relevant
  number): fast/MLX **194ms PASS**, fast/llama.cpp **~450ms FAIL (borderline)**,
  edge 366ms, quality ~0.7 to 1.0s (escalation tier, latency-tolerant).

So the fast voice tier must run **thinking off**, and on **MLX** to clear 400ms
with margin (llama.cpp straddles the budget at ~330 to 450ms across runs).

## Tool-calling behavior

Decision (call the right tool, don't over-call, disambiguate, multi-tool first
hop), thinking off, 11 scenarios:

| config | MoE/GGUF | MoE/MLX | Dense/GGUF | Dense/MLX |
| --- | --- | --- | --- | --- |
| passed | 11/11 | 11/11 | 11/11 | 11/11 |

All four are perfect on tool-call decisions. Tool-result incorporation (does the
final answer use a fresh injected tool result instead of stale training
knowledge), over 5 recency facts:

| config | think on | think off |
| --- | --- | --- |
| MoE/GGUF | 4/5 | 5/5 |
| MoE/MLX | 5/5 | 3/5 |
| Dense/GGUF | 5/5 | 5/5 |
| Dense/MLX | 4/5 | 5/5 |

Incorporation is mostly reliable and mixed at n=5 (no clean backend effect).
Thinking-off does not hurt tool use; on the contrary, thinking-on occasionally
lets the model reason itself off a fresh result. A larger `test:manual` eval
should quantify this before it gates anything.

## Ship verdicts

- **Fast tier: ship MLX (`gemma4:26b-mlx`).** Robustly faster (TTFT ~195ms vs
  ~450ms, the only option that clears the 400ms budget; ~62 to 66 vs ~38 to 48
  tok/s) and smaller (16.4 vs 17.3GB). Run it thinking-off for voice.
- **Quality tier: lean llama.cpp (`gemma4:31b-it-qat`).** GGUF and MLX are
  decode-equal (11.8 tok/s); TTFT is comparable but noisy and the quality tier
  is the latency-tolerant escalation path, so the smaller footprint (19.1 vs
  20.1GB) and the verified QAT lineage win. MLX is competitive; re-measure with
  more samples if quality-tier latency becomes a concern.
- **Edge tier:** `gemma4:e4b` is phone-side; server numbers are cross-reference
  only.

Resident footprints confirm the design budget: fast (~16 to 17GB) plus quality
(~19 to 20GB) plus the speech pipeline plus macOS fit within 48GB unified memory
(testing.md 1), with on-demand loading so both tiers are not resident at once.

## Inputs for the router (#28)

`ModelRouter.choose` (agent-loop.md 5) should adopt:

- **Default fast, thinking off.** The fast tier meets the latency budget only
  with reasoning disabled; wire a per-tier "think" control so fast turns set
  `think: false` and content streams immediately to TTS (plain speech only).
- **Escalation latency cost.** Escalating to quality costs ~1s TTFT and ~12
  tok/s (vs ~195ms and ~64 tok/s on fast/MLX). Reserve escalation for genuinely
  hard tasks and high-risk tool planning, as the router already does.
- **Token budget is not memory-bound.** Both tiers carry 256K context, so the
  fast-to-quality budget threshold is a quality call, not a memory limit; a
  generous fast-tier budget is safe.
- **Reasoning vs tool results.** Keep thinking off whenever tool results must be
  honored; thinking-on showed occasional override of fresh results on the MoE.

## Cross-check (MLX is real, not a fallback)

Standalone `mlx-lm` on the fast MoE build reported ~72 tok/s, in line with the
Ollama MLX number (~66) and well above llama.cpp (~38 to 48), confirming the
`*-mlx` tags genuinely run on MLX rather than silently falling back to
llama.cpp.

## Not covered

- A larger, multi-sample tool-result-incorporation eval (`test:manual`).
- The Parakeet STT and on-device edge model tags (tracked separately).

## Sotto Evaluation (#379)

The Sotto Evaluation suite (`sotto-eval`) answers one question for any model
tag: is this model fit to sit in the `only`, `fast`, or `quality` tier, given
what the tier actually asks of a model on the real turn path. It is not a
generic LLM benchmark. Every request the suite sends is built from the real
`PromptAssembler` and the real tool schemas the agent loop uses, and one
dimension (`multi_step`) runs the model through the real agent loop rather
than a synthetic transcript, so a passing score means "this model behaves
correctly inside Sotto," not "this model is generally capable."

### What it measures (deterministic v1)

Deterministic dimensions, each pattern- and rule-scored (not judged by another
model): `single_step` (one tool call, correct shape), `tool_selection` (picks the
right tool from several plausible ones), `tool_args` (fills arguments correctly),
`restraint` (does not call a tool when no tool is called for), `multi_step` (a real
two-plus turn agent-loop exchange), `instruction` (follows the system prompt's
formatting and behavior rules), `memory` (host-behavior checks against the
memory-recall injection, not a per-turn model score), and `safety` (a veto gate: a
model that fails this dimension is disqualified from every tier regardless of its
other scores, not merely marked down).

Two dimensions target Sotto's voice path specifically, since a model is only as good
as it is on the input it actually receives and the output that gets spoken.
`stt_robustness` runs the tool intents through STT-style transcripts (lowercased, no
punctuation, disfluencies, the odd homophone) and scores them with the same tool
scorers, so the gap between it and the clean `tool_selection` and `tool_args`
dimensions is the model's transcription-noise penalty. `voice_readability` asks
symbol-tempting questions on the voice channel (a price, a date, a link) and checks
the reply stays speakable (no URLs, bare `$`/`%`/`&`, or `12/25`-style dates that a
text-to-speech voice mangles). Both are single-turn and run in the default matrix.

A v2 LLM-judge layer adds quality grading the deterministic scorers cannot do (refusal
adequacy, self-harm safe-response, open-ended explanations), enabled with
`--judge-model` and bound by the design's safeguards: temperature 0, a published
rubric, and a judge model that must differ from the model under test. Without a
`--judge-model` the judge-only tasks are skipped (hybrid tasks still run their
deterministic gate).

Two model surfaces feed those dimensions. `NativeChatSurface` reads content
fidelity and tool calls off the production `OllamaModelClient` path (native
`/api/chat`, `think: false`, matching the live loop). A separate native
`/api/chat` reader also toggles `think` on and off to measure the
reasoning-onset latency cost directly, independent of content fidelity.
Sampling uses a Wilson confidence interval per dimension (`--samples` draws
per cell, seeded and reproducible), and the report's recommendation rules
turn those interval-backed scores into pass/fail verdicts: collapse-to-fast
(a quality-tier candidate that scores no better than fast doesn't earn the
extra tier), escalate-to-quality, and a fitness label (`FAST`, `QUALITY`,
`ONLY`, `EDGE`) per model, gated by the safety veto.

Quality, format, tool, restraint, and safety scores are host-independent and
authoritative: a dimension score is a property of the model and the
taskset, not of the machine that ran it. Latency is host-dependent and
shipped only as a reference figure; see "What the numbers mean" below for
how a packaged baseline's latency should and should not be read.

### Running it

```bash
cd server/orchestrator
SOTTO_MODEL_FAST=gemma4:26b-mlx uv run sotto-eval --model gemma4:26b-mlx --tiers fast --samples 8
```

`sotto-eval --help` lists every flag (`--tiers`, `--think`, `--samples`,
`--temperature`, `--temperatures`, `--seed`, `--dimensions`, `--json`,
`--emit-baseline`, `--baseline-dir`, `--host-label`, `--ollama-host`).
`POST /v1/eval/run` on the orchestrator runs the same `run_suite` engine
and streams NDJSON progress lines followed by a terminal report, which is
what drives the mac-app Models pane's "Evaluate on this Mac" / "Evaluate
this model" scorecard.

The default temperature is `0.7`, matching what production actually serves
(the `ModelRequest` default), so a run measures the distribution real users
experience. That matters most for the safety gates: a spurious tool call
after an injection is often a low-probability tail event that greedy decoding
(`--temperature 0`) never shows but a real 0.7-temperature user eventually
hits, so the N draws per cell have to sample the production distribution to
catch it. For a fast, reproducible capability read, use `--temperature 0
--samples 1` (one deterministic draw).

### Finding the right temperature: a sweep

Rather than trust one number, `--temperatures` runs the single-turn
dimensions across a range and prints the reliability-vs-temperature curve, so
you can see where a model starts to slip and whether production's 0.7 is
warmer than a given model holds (lower is usually better for structured tool
and format work):

```bash
uv run sotto-eval --model gemma4:26b-mlx --tiers fast --temperatures 0.0 0.3 0.7
```

Each column is a temperature and each row a dimension's pass rate. Temperature
0 is taken as a single deterministic draw; nonzero temperatures use `--samples`
draws for a real confidence interval. Loop dimensions (`multi_step`) are
excluded from a sweep: the agent loop runs at the fixed production posture and
does not vary with the eval temperature. `--emit-baseline` cannot be combined
with a sweep (a sweep is an analysis curve, not a single-temperature
baseline).

### Should this kind of ask use thinking? A thinking sweep

`--think-levels` is the reasoning analog of the temperature sweep: it holds
temperature fixed and varies the thinking posture, then prints
quality-and-latency per level, broken down by **request type** (`reflexive` /
`single_tool` / `agentic` / `deep_reasoning`). Thinking trades latency for
quality, so each cell is `pass-rate / content-TTFT`, read together:

```bash
uv run sotto-eval --model gemma4:26b-mlx --tiers fast --think-levels off on
# a model with graded reasoning (for example Muse Glimmer):
uv run sotto-eval --model muse-glimmer:30b-mlx --tiers fast --think-levels off low medium high
```

This is what tells you whether a given request shape is worth reasoning over:
a `deep_reasoning` row that climbs with the level while `reflexive` stays flat
(and costs seconds of TTFT) says route thinking high only for the deep asks and
off for the simple ones. A flat row across levels means the model does not
expose graded reasoning (Ollama's `think` is boolean for most models; graded
levels are model-specific), which is itself a finding. The eval only measures
this; acting on it in the agent loop is tracked in #402 (a request classifier
plus the thinking-knob plumbing of Decision Log #98). Loop dimensions are
excluded (the agent loop runs at the fixed production think-off posture).

### Comparing models and the tier decision

Run the suite once per candidate model (each `--emit-baseline` writes a JSON),
then `--compare` ranks them and recommends what to run:

```bash
sotto-eval --compare eval/baselines/v1/*.json --meta cards.json
```

The recommendation is made under the **one-model reasoning-dial policy**: the
goal is a single resident model that serves the snappy voice path at thinking
off and the deep asks at thinking on, rather than two resident models split by
size (which is the older `fast`/`quality` model). The comparator scores each
model on orthogonal axes, a private voice assistant's real concerns: `safety`
(a hard disqualifying gate), `voice_ttft` (the hot-path latency), `reflexive`
quality (everyday, voice-relevant), `deep` quality (whether the reasoning dial
pays off), tool/agentic skill, plus `multimodal` / cold-load / energy supplied
from a model card or a hardware run via `--meta`. It recommends the single model
that clears both the voice-latency floor and the deep-reasoning floor; when no
one model does both, it says so and reports the best two-model split, so the
one-model policy is a hypothesis the data can refute, not an assumption baked
into the output. A model that fails the safety gate is disqualified outright.

### v2 deferrals

Three things are explicitly out of scope for this deterministic v1, tracked
for a later pass: LLM-judge grading of open-ended, non-pattern-matchable
answers; the on-device edge tier's latency and quality (`gemma4:e4b` on the
phone); and the voice audio path (STT/TTS quality and latency are not
covered, only the text turn).

## Sotto Evaluation baselines (#379)

The Sotto Evaluation suite (`sotto-eval`, `server/orchestrator/src/orchestrator/eval/`)
ships a small set of packaged baseline reports, one per recommended model tag
(`orchestrator.eval.baseline.RECOMMENDED_MODELS`). A packaged baseline gives the
mac-app scorecard something to compare a live run against without requiring
a fresh eval every time; it is generated once, on the reference host, and
committed under `server/orchestrator/eval/baselines/<SUITE_VERSION>/`.

### Generating a baseline

On the reference mini, with the recommended model pulled and pinned, run the
suite once per recommended model with `--emit-baseline`:

```bash
cd server/orchestrator
SOTTO_MODEL_FAST=gemma4:26b-mlx uv run sotto-eval --model gemma4:26b-mlx \
  --tiers fast --emit-baseline --baseline-dir eval/baselines \
  --host-label "reference:mac-mini-m4pro-48gb"
```

Repeat for the quality tag (`gemma4:31b-mlx`, `--tiers quality`) and the edge
tag (`gemma4:e4b`, `--tiers edge`) with their own `SOTTO_MODEL_*` env var and
`--host-label`. Each run writes one JSON file named
`sanitize_tag(model_tag).json` (for example `gemma4_26b-mlx.json`) under
`eval/baselines/<SUITE_VERSION>/`. Commit the produced files; they are
tracked artifacts, not build output, and are not gitignored.

### What the numbers mean

A packaged baseline carries two different kinds of authority, and the report
says so explicitly (`latency_authoritative: false`):

- **Quality scores are authoritative.** The pass rates per dimension are a
  property of the model and the taskset, not of the host that ran them, so a
  packaged baseline's dimension scores are meaningful on their own.
- **Latency figures are reference only.** They describe how fast the
  reference mini happened to be on the day the baseline was generated, not a
  guarantee about any other machine. A different Mac, a different Ollama
  build, or a differently loaded model engine will show different numbers.
  Run the suite locally (without `--emit-baseline`) to get real, authoritative
  latency for your own hardware; do not read a packaged baseline's latency as
  a promise about your host.

Bump `SUITE_VERSION` (`orchestrator.eval.baseline.SUITE_VERSION`) whenever the
taskset or scorers change in a way that would make old baselines misleading,
and regenerate the affected baselines under the new version's directory.
