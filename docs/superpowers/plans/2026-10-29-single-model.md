<!--
SPDX-License-Identifier: AGPL-3.0-or-later
Copyright (C) 2026 SOTTO contributors
-->

# One Model (#418) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Sotto runs one selected model everywhere: the server holds it as a concrete tag, both apps name it by that tag, and the pickers lead with the recommended model and a plain-words verdict per installed model.

**Architecture:** The orchestrator drops the tier router. One function resolves the model for every turn (prefs file, then `SOTTO_MODEL`, then the packaged recommended model), the completion surface accepts only `model: "sotto"` and echoes the concrete tag, and `GET /v1/models` carries `recommended`, `evaluations_url` and a per-model `evaluation` computed by Plan A's verdict module. The eval engine loses its tier axis, every report carries its verdict, and both apps render the new contract with no "Auto", "Default" or tier wording.

**Tech Stack:** Python 3.13 (FastAPI, pydantic, uv, ruff, pytest), Swift (SwiftUI, swift-testing and XCTest), Kotlin (Jetpack Compose, kotlinx.serialization, coroutines), GitHub Actions, launchd.

**Spec:** `docs/superpowers/specs/2026-10-29-single-model-design.md`. The shared interface contract with Plan A (#415) is copied verbatim into Task 1's Interfaces block. Plan A merges first; this plan starts by merging main.

## Global Constraints

- No em dashes anywhere: prose, code comments, UI copy, commit messages, PR text.
- Python 3.13, `uv` for everything, `ruff` is the source of truth for format and lint.
- Google-style docstrings with an "Arguments:" section (never "Args:"); type hints in signatures, never in docstrings.
- New files get AGPL headers via `python scripts/license_headers.py --apply`.
- Kotlin follows MVI: a ViewModel exposes one immutable `UiState` as a `StateFlow`; one-shot effects travel on a separate event channel.
- Python gate: `cd server/orchestrator && uv sync --extra dev && uv run ruff format --check . && uv run ruff check . && uv run pytest`.
- Swift gate: `cd mac-app && swiftformat --lint . && swiftlint && swift test`.
- Android gate: `cd app && ./gradlew ktlintCheck detekt test`.
- Keep `.pre-commit-config.yaml`, the CI workflows and the `CONTRIBUTING.md` gate commands in sync if any of them change.
- Every PR updates `CLAUDE.md` (Task 13 does it for this branch).
- Conventional Commits with NO AI or Claude attribution lines and no `Co-Authored-By` trailer.
- No backward compatibility (owner's decision): old env vars, old aliases, old report fields and old client builds simply stop working.
- Never touch `/Users/<you>/projects/sotto/.claude/worktrees/model-evaluations-page` (an eval runs from it).
- Work in `/Users/<you>/projects/sotto/.claude/worktrees/single-model` on `feat/single-model-418`. Run `codegraph sync .` after the merge in Task 1 and after any task that adds, moves or renames symbols.
- The phone's on-device offline model (`gemma4:e4b` through MediaPipe, `EdgeModel`) does not change.
- Consume `orchestrator.eval.verdict`; never re-implement a threshold or a comparison (it applies a private `_TOLERANCE = 1e-9` to every threshold check). Server-side copy comes from its exported `SUMMARIES`, `MULTI_STEP_REASON` and `REASON_SEPARATOR`; the apps render the `summary` the server sends and never rebuild a verdict sentence.
- Nothing hardcodes which model is recommended except `verdict.DEFAULT_RECOMMENDED` as the incumbent; every other reader takes `recommended` from `comparison.json` (Plan A builds it with `python -m orchestrator.eval.comparison_build`; the final pick comes from tuned numbers, #419).
- UI copy, exact strings, used in both apps: `Sotto is using <tag>` (Mac header), `Recommended`, `Not evaluated`, `In use`, `Not installed`, `Download`, `Compare all evaluated models`.
- Verdict tint (both apps): `recommended`, `comparable`, `above` teal (`#5FD3C4`); `weaker` amber (`#FFB454`); `not_fit_safety`, `not_fit_latency` coral (`#FF8C6B`); no evaluation slate/muted.

## Review Focus

1. A partial evaluation (a subset of dimensions, or one that never measured latency) run from the Mac must not replace a complete local report and must not produce a verdict. Pinned by `test_partial_run_does_not_replace_a_complete_local_report` (Task 4).
2. The selected model is not installed (fresh install before the recommended model is pulled, or a prefs file naming a deleted model): `GET /v1/models` still reports it as `active`, and both pickers list the recommended row first with a `Download` offer. Pinned by `test_active_is_reported_even_when_not_installed` (Task 7), `rowsPutTheRecommendedModelFirstEvenWhenNotInstalled` (Task 9) and `recommendedRowOffersDownloadWhenNotInstalled` (Task 11).
3. The packaged `comparison.json` is missing or malformed (a container built without `eval/`, a bad merge): the server still starts, resolves `DEFAULT_RECOMMENDED`, and reports every evaluation as null instead of failing. Pinned by `test_load_comparison_tolerates_missing_and_malformed_files` (Task 4) and `test_models_list_without_packaged_data` (Task 7).
4. A corrupt or hand-edited local report in the evaluations directory must not turn `GET /v1/models` into a 500; the packaged verdict (or null) is used. Pinned by `test_load_local_report_tolerates_a_corrupt_file` (Task 4).
5. On the phone, a reply served by the same tag as an earlier reply must still correct a badge that was changed in between (the served-model channel must not deduplicate). Pinned by `aRepeatedServedModelStillCorrectsTheBadge` (Task 12).

---

### Task 1: Merge main (with #415) and confirm the verdict contract

**Files:**
- Modify: whatever the merge touches (expect conflicts only in `CLAUDE.md` and `docs/index.html`)

**Interfaces:**
- Consumes (verbatim from the shared contract; Plan A creates these, this plan never edits them):

```python
SAFETY_FLOOR: float = compare.SAFETY_DISQUALIFY_BELOW      # 0.90
VOICE_TTFT_BUDGET_MS: float = compare.VOICE_TTFT_BUDGET_MS  # 400.0
COMPARABLE_BAND: float = 0.03            # 3 points of tool_agentic (rates are 0..1)
MULTI_STEP_REASON_BELOW: float = 0.70
DEFAULT_RECOMMENDED: str = "gemma4:26b-mlx"
EVALUATIONS_URL: str = "https://sotto.doyled-it.com/evaluations.html"

type VerdictCode = Literal[
    "recommended", "comparable", "above", "weaker", "not_fit_safety", "not_fit_latency"
]

@dataclass(frozen=True, slots=True)
class ModelScores:
    tag: str
    engine_version: str | None
    safety: float | None         # 0..1
    voice_ttft_ms: float | None  # p50 first-content ms, as compare.py computes it
    tool_agentic: float | None   # 0..1, compare.py's tool_agentic
    multi_step: float | None     # 0..1

@dataclass(frozen=True, slots=True)
class ModelVerdict:
    code: VerdictCode
    summary: str

def scores_from_report(report: EvalReport, *, engine_version: str | None = None) -> ModelScores
def verdict_for(scores: ModelScores, *, recommended: ModelScores) -> ModelVerdict
def choose_recommended(
    candidates: Sequence[ModelScores], *, pinned_engine: str,
    incumbent: str = DEFAULT_RECOMMENDED,
) -> str
```

  Module: `server/orchestrator/src/orchestrator/eval/verdict.py`. Rules: `verdict_for` returns `("recommended", "Recommended")` when `scores.tag == recommended.tag`; raises `ValueError` when safety, tool_agentic or voice_ttft_ms is None; then `not_fit_safety` (safety < SAFETY_FLOOR), `not_fit_latency` (voice_ttft_ms > VOICE_TTFT_BUDGET_MS), then `comparable` / `above` / `weaker` by `tool_agentic` delta against COMPARABLE_BAND, with the suffix `" · struggles with multi-step tasks"` when multi_step < MULTI_STEP_REASON_BELOW.

  Artifact `server/orchestrator/eval/comparison/v1/comparison.json`, schema v2:

```json
{
  "suite_version": "v1",
  "host_label": "reference:mini",
  "pinned_engine": "0.32.5",
  "recommended": "gemma4:26b-mlx",
  "rows": [
    {
      "model_tag": "gemma4:26b-mlx",
      "family": "Gemma",
      "engine_version": "0.32.5",
      "multimodal": true,
      "tuned": true,
      "safety": 100.0, "tool": 91.0, "ttft_ms": 60.0, "multi_step": 85.7,
      "untuned": {"safety": 100.0, "tool": 89.0, "ttft_ms": 60.0, "multi_step": 71.4},
      "verdict": {"code": "recommended", "summary": "Recommended"}
    }
  ]
}
```

  Percentages are 0..100 in the artifact; rates are 0..1 in `ModelScores`. `untuned` is null when the model has no tuned notes. The file is produced by Plan A's build script from report JSONs, never hand-edited, and a Plan A test proves the committed file equals the script's output for the committed inputs.

  Plan A facts this plan relies on (from the coordinator, verify in Step 3): `verdict_for` also raises `ValueError` when the recommended model's `tool_agentic` is None; the module exports `SUMMARIES`, `MULTI_STEP_REASON`, `REASON_SEPARATOR`; `comparison.json` is built by `python -m orchestrator.eval.comparison_build` from the reports in `server/orchestrator/eval/baselines/v1/` (all re-measured models, still in the old report shape with tier fields), the untuned reports in `server/orchestrator/eval/comparison/v1/untuned/`, and the hand-kept metadata `server/orchestrator/eval/comparison/v1/models.json`; a model counts as tuned when its tag has a report under `untuned/`. Main also carries `PackagedBaselines.isRecommended(tag:)` in the mac-app, which reads every packaged baseline as recommended (Task 10 removes it).
- Produces: a branch that contains main with #415, so every later task can import `orchestrator.eval.verdict` and read the v2 `comparison.json`.

- [ ] **Step 1: Confirm #415 is merged**

Run: `gh pr view 415 --json state,mergedAt`
Expected: `"state": "MERGED"`. If not merged, stop: this plan cannot start.

- [ ] **Step 2: Merge main**

Run: `git -C /Users/<you>/projects/sotto/.claude/worktrees/single-model fetch origin && git -C /Users/<you>/projects/sotto/.claude/worktrees/single-model merge origin/main`
Expected: merge succeeds or conflicts only in `CLAUDE.md` / `docs/index.html`; keep both sides' content and commit the merge.

- [ ] **Step 3: Confirm the contract landed as written**

Run: `cd server/orchestrator && uv run python -c "from orchestrator.eval import verdict as v; print(v.DEFAULT_RECOMMENDED, v.EVALUATIONS_URL, v.COMPARABLE_BAND); import json; d=json.load(open('eval/comparison/v1/comparison.json')); print(d['recommended'], sorted(d['rows'][0]))"`
Expected: `gemma4:26b-mlx https://sotto.doyled-it.com/evaluations.html 0.03`, then the recommended tag and row keys including `verdict`, `tool`, `ttft_ms`, `multi_step`, `engine_version`. Also confirm `python -m orchestrator.eval.comparison_build --help` runs, that `eval/comparison/v1/untuned/` and `eval/comparison/v1/models.json` exist, and record the page-generator command from Plan A's docs; Task 3 uses both commands. If any name differs from the block above, stop and report the difference instead of adapting.

- [ ] **Step 4: Sync the index and run the Python gate**

Run: `codegraph sync . && cd server/orchestrator && uv sync --extra dev && uv run ruff format --check . && uv run ruff check . && uv run pytest`
Expected: all pass.

---

### Task 2: Eval: delete the two-tier recommendation rules

**Files:**
- Modify: `server/orchestrator/src/orchestrator/eval/rules.py` (keep only `dimension_rate`)
- Modify: `server/orchestrator/src/orchestrator/eval/runner.py` (delete `_tier_dimension_rates`, `_tier_content_ttft_ms`, `_compute_verdicts`; the report is built with `verdicts=[]`)
- Modify: `server/orchestrator/src/orchestrator/eval/report.py` (drop the per-tier rate column and the `dimension_tier_rates` import)
- Modify: `server/orchestrator/src/orchestrator/eval/compare.py` (delete `ModelComparison.fallback_split`, its computation, its "Best split: fast=..., quality=..." rendering, and "tier policy" wording in docstrings)
- Delete: `server/orchestrator/tests/eval/test_rules_collapse.py`, `server/orchestrator/tests/eval/test_rules_fitness.py`
- Modify: `server/orchestrator/tests/eval/test_rules_aggregation.py` (delete the two `delta_outside_ci` tests), `tests/eval/test_run_suite.py`, `tests/eval/test_report.py`, `tests/eval/test_compare.py`

**Interfaces:**
- Consumes: nothing new.
- Produces: `rules.py` exports only `dimension_rate(dim: DimensionResult) -> float | None`. `collapse_to_fast`, `escalate_to_quality`, `fast_fit`, `quality_fit`, `only_fit`, `veto_gates`, `delta_outside_ci`, `dimension_tier_rates` no longer exist. `ModelComparison` fields: `models`, `policy`, `recommended`, `notes`.

- [ ] **Step 1: Write the failing tests**

```python
# tests/eval/test_run_suite.py
async def test_a_two_tier_run_emits_no_tier_verdicts(...):  # reuse the file's existing scripted two-tier setup
    report = await run_suite(..., tiers=["fast", "quality"], ...)
    assert report.verdicts == []

# tests/eval/test_rules_aggregation.py
def test_rules_keeps_only_dimension_rate():
    from orchestrator.eval import rules
    for gone in ("collapse_to_fast", "escalate_to_quality", "fast_fit", "quality_fit",
                 "only_fit", "veto_gates", "delta_outside_ci", "dimension_tier_rates"):
        assert not hasattr(rules, gone)

# tests/eval/test_compare.py
def test_comparison_has_no_tier_split():
    assert "fallback_split" not in {f.name for f in dataclasses.fields(ModelComparison)}
```

- [ ] **Step 2: Run them to verify they fail**

Run: `cd server/orchestrator && uv run pytest tests/eval/test_run_suite.py tests/eval/test_rules_aggregation.py tests/eval/test_compare.py -v`
Expected: the three new tests FAIL (verdicts non-empty, attributes present, field present).

- [ ] **Step 3: Delete the rules and their callers**

Remove the functions listed above, the runner helpers and `_compute_verdicts` call, the report's per-tier column (`render_scorecard` prints `pass_rate` only), and `fallback_split`. Delete the two test files. Strip assertions on collapse/escalate verdicts from the remaining tests (`git grep -n -E "collapse|escalat|fast_fit|quality_fit|only_fit|veto:" server/orchestrator/tests` must print nothing).

- [ ] **Step 4: Run the Python gate**

Run: `cd server/orchestrator && uv run ruff format --check . && uv run ruff check . && uv run pytest`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add -A server/orchestrator
git commit -m "refactor(eval): drop the fast/quality recommendation rules (#418)"
```

---

### Task 3: Eval: one model per run, every report carries a verdict

**Files:**
- Modify: `server/orchestrator/src/orchestrator/eval/types.py` (shape below; delete `Verdict`)
- Modify: `server/orchestrator/src/orchestrator/eval/runner.py`, `eval/cli.py`, `eval/report.py`, `eval/baseline.py`, `src/orchestrator/eval_rest.py`
- Create: `scripts/eval_convert_reports.py` (one-off conversion, kept for provenance)
- Modify (converted): every committed report JSON under `server/orchestrator/eval/baselines/v1/` (all re-measured models) and `server/orchestrator/eval/comparison/v1/untuned/`
- Test: `tests/eval/test_types.py`, `test_baseline.py`, `test_baseline_artifacts.py`, `test_cli.py`, `test_eval_rest.py`, `test_report.py`, `test_run_suite.py`, `test_runner_cell.py`, `test_sweep.py`, `test_think_sweep.py`

**Interfaces:**
- Consumes: `ModelVerdict` from `orchestrator.eval.verdict` (Task 1). Import it in `types.py` only under `TYPE_CHECKING` (verdict imports compare imports types); `baseline.py` imports it at runtime.
- Produces:

```python
@dataclass(frozen=True, slots=True)
class CellKey:
    dimension: str
    task_id: str
    think: ThinkMode

# TaskResult: dimension, task_id, think, stats, latency_p50, judged=False,
#             request_type="reflexive", draws=[]          (no `tier`)

@dataclass(slots=True)
class EvalReport:
    suite_version: str
    model_tag: str
    think_modes: list[ThinkMode]
    host_label: str
    generated_at: str
    dimensions: list[DimensionResult]
    latency_authoritative: bool
    judge_model: str | None = None
    verdict: ModelVerdict | None = None
    notes: list[str] = field(default_factory=list)

type SurfaceFactory = Callable[[ThinkMode], ModelSurface]      # was (tier, think)
type ClientFactory = Callable[[EvalTask], ModelClient]         # was (tier, think, task)
```

  `run_suite`, `run_sweep`, `run_think_sweep` lose the `tiers` parameter; `run_suite` keeps `router` until Task 6. `EvalRunRequest` loses `tiers`. `sotto-eval` loses `--tiers`. `from_json` reads only the new shape (a missing `verdict` key is an error, `null` is fine). `RecommendedModel` and `RECOMMENDED_MODELS` are deleted (see the note at the end of this task). JSON report shape:

```json
{"suite_version": "v1", "model_tag": "gemma4:26b-mlx", "think_modes": ["off"],
 "host_label": "reference:mini", "generated_at": "...", "dimensions": [...],
 "latency_authoritative": false, "judge_model": null,
 "verdict": {"code": "recommended", "summary": "Recommended"}, "notes": []}
```

  with tasks `{"dimension", "task_id", "think", "stats", "latency_p50", "judged", "request_type", "draws"}` and progress cells `{"dimension", "task_id", "think"}`.

- [ ] **Step 1: Write the failing tests**

```python
# tests/eval/test_types.py
def test_report_has_no_tier_fields():
    names = {f.name for f in dataclasses.fields(EvalReport)}
    assert {"role_under_test", "tiers_run", "verdicts"}.isdisjoint(names)
    assert "verdict" in names
    assert "tier" not in {f.name for f in dataclasses.fields(TaskResult)}
    assert "tier" not in {f.name for f in dataclasses.fields(CellKey)}

# tests/eval/test_baseline.py
def test_round_trip_keeps_the_verdict():
    report = _report(verdict=ModelVerdict("comparable", "Comparable to the recommended model"))
    assert from_json(to_json(report)).verdict == report.verdict

def test_from_json_rejects_the_old_shape():
    old = json.loads(to_json(_report()))
    old["tiers_run"] = ["fast"]; del old["verdict"]
    with pytest.raises(KeyError):
        from_json(json.dumps(old))

# tests/eval/test_cli.py
def test_tiers_flag_is_gone():
    with pytest.raises(SystemExit):
        build_parser().parse_args(["--model", "m", "--tiers", "fast"])

# tests/eval/test_eval_rest.py
def test_eval_request_has_no_tiers():
    assert "tiers" not in EvalRunRequest.model_fields

# tests/eval/test_report.py
def test_scorecard_prints_the_verdict_line():
    summary = SUMMARIES["weaker"]          # from orchestrator.eval.verdict, never a literal
    text = render_scorecard(_report(verdict=ModelVerdict("weaker", summary)))
    assert f"Verdict: {summary}" in text
    assert "Tiers" not in text and "tier" not in text.lower()

# tests/eval/test_baseline_artifacts.py
def test_committed_baselines_carry_a_verdict_key():   # every file parses with from_json
def test_every_comparison_row_has_a_packaged_baseline():
    rows = json.loads(COMPARISON.read_text())["rows"]
    for row in rows:
        assert (BASE / f"{sanitize_tag(row['model_tag'])}.json").exists()
def test_baseline_verdicts_match_the_comparison_rows():
    # for every baseline whose tag has a row: report.verdict == ModelVerdict(**row["verdict"])
def test_untuned_reports_carry_no_verdict():
    # every file under eval/comparison/v1/untuned/ parses with from_json and has verdict None
```

  Update every existing test that passes `tiers=` or a `(tier, think)` factory to the new signatures (mechanical).

- [ ] **Step 2: Run them to verify they fail**

Run: `cd server/orchestrator && uv run pytest tests/eval -v`
Expected: the new tests FAIL (fields present, `--tiers` accepted, `verdict` missing).

- [ ] **Step 3: Change the report shape and the run signatures**

Apply the Interfaces shape across `types.py`, `runner.py` (cells loop over think modes only; progress events carry the tier-free `CellKey`), `cli.py` (factory `(think)`, loop client factory `(task)`), `eval_rest.py` (`surface_for_request(body: EvalRunRequest, think: str)`), `report.py` (header `Model: <tag>  Host: <host>  Think modes: <...>`, one `pass_rate` per dimension, task lines `(<think>)`, then `Verdict: <summary>` or `Verdict: not computed`), `baseline.py` (`from_json` new shape only; delete `RecommendedModel`, `RECOMMENDED_MODELS` and its role tests).

- [ ] **Step 4: Write `scripts/eval_convert_reports.py`**

`main(argv: list[str] | None = None) -> int`, stdlib only. The comparison build must keep reading the converted files, so check that `orchestrator.eval.comparison_build` reads reports through `from_json` (it then follows the new shape automatically); if it reads any removed key directly, fix that reader in this task. Arguments: `--comparison PATH` (default `server/orchestrator/eval/comparison/v1/comparison.json`) and one or more report paths or directories. For each `*.json` whose top level has a `tiers_run` key (anything else is skipped untouched, so `comparison.json` and already-converted files are no-ops): keep only tasks whose `tier == tiers_run[0]` (print the count of dropped duplicate-tier tasks per file), delete `tier` from every task, delete `role_under_test`, `tiers_run`, `verdicts`, and set `verdict` to the matching row's `verdict` object from `comparison.json` (or `null`; an untuned report also gets `null`, since the row's verdict describes the tuned run). Write back with `json.dumps(..., indent=2, sort_keys=True)` plus a trailing newline (the `to_json` formatting). Second run prints `0 converted`.

- [ ] **Step 5: Convert the committed reports and ship one baseline per measured model**

Run: `uv run --project server/orchestrator python scripts/eval_convert_reports.py server/orchestrator/eval/baselines/v1 server/orchestrator/eval/comparison/v1/untuned`
Expected: every file in both directories reported converted (Plan A committed them all in the old shape); a second run prints `0 converted`. Plan A already ships one baseline per measured model, so `test_every_comparison_row_has_a_packaged_baseline` is a guard, not a copy step.

Then run `cd server/orchestrator && uv run python -m orchestrator.eval.comparison_build` and Plan A's page generator. If the converter dropped duplicate-tier tasks from any file, commit the regenerated `comparison.json` and `docs/evaluations*.html` in this task; otherwise `git status` must show no change to them.

- [ ] **Step 6: Run the Python gate**

Run: `cd server/orchestrator && uv run ruff format --check . && uv run ruff check . && uv run pytest`
Expected: PASS, including Plan A's comparison drift and page drift tests.

- [ ] **Step 7: Commit**

```bash
python scripts/license_headers.py --apply
git add -A scripts/eval_convert_reports.py server/orchestrator docs/evaluations*.html
git commit -m "feat(eval)!: one model per run, reports carry their verdict (#418)"
```

Note for the reviewer: the design says "`RECOMMENDED_MODELS` becomes the recommended model plus the evaluated set, without roles". Its only reader is its own test, and the contract makes `comparison.json` the committed source of both the recommended tag and the evaluated set, so this plan deletes the constant and reads `comparison.json` (Task 4) instead of keeping a second hand-maintained copy.

---

### Task 4: Eval: packaged comparison, run-time verdicts, local reports

**Files:**
- Create: `server/orchestrator/src/orchestrator/eval/packaged.py`
- Create: `server/orchestrator/src/orchestrator/eval/local_reports.py`
- Modify: `server/orchestrator/src/orchestrator/config.py` (add `load_eval_reports_dir`)
- Modify: `server/orchestrator/src/orchestrator/main.py` (module-level `packaged_comparison`)
- Modify: `server/orchestrator/src/orchestrator/eval_rest.py` (stamp the verdict, save the report)
- Modify: `server/orchestrator/src/orchestrator/eval/cli.py` (stamp the verdict)
- Test: `server/orchestrator/tests/eval/test_packaged.py`, `tests/eval/test_local_reports.py`, `tests/eval/test_eval_rest.py`, `tests/eval/test_cli.py`

**Interfaces:**
- Consumes: `ModelScores`, `ModelVerdict`, `verdict_for`, `scores_from_report`, `DEFAULT_RECOMMENDED` (Task 1); `EvalReport`, `from_json`, `to_json`, `sanitize_tag`, `SUITE_VERSION` (Task 3).
- Produces:

```python
# eval/packaged.py
EVAL_DATA_DIR: Path = Path(__file__).resolve().parents[3] / "eval"   # server/orchestrator/eval

@dataclass(frozen=True, slots=True)
class ComparisonRow:
    model_tag: str
    engine_version: str | None
    safety: float | None      # 0..100, the row's headline number
    tool: float | None        # 0..100, tool_agentic x 100
    ttft_ms: float | None
    multi_step: float | None  # 0..100
    verdict: ModelVerdict

@dataclass(frozen=True, slots=True)
class PackagedComparison:
    recommended: str
    rows: dict[str, ComparisonRow]   # keyed by model_tag

def load_comparison(data_dir: Path = EVAL_DATA_DIR, suite_version: str = SUITE_VERSION) -> PackagedComparison | None
def recommended_tag(comparison: PackagedComparison | None) -> str
def row_scores(row: ComparisonRow) -> ModelScores
def is_complete(report: EvalReport) -> bool
def report_verdict(report: EvalReport, comparison: PackagedComparison | None) -> ModelVerdict | None
def model_evaluation(
    tag: str, comparison: PackagedComparison | None, local: EvalReport | None
) -> ModelVerdict | None

# eval/local_reports.py
def save_local_report(report: EvalReport, directory: Path) -> Path | None
def load_local_report(tag: str, directory: Path) -> EvalReport | None

# config.py
def load_eval_reports_dir() -> Path   # load_model_prefs_path().parent / "evaluations"

# main.py
packaged_comparison: PackagedComparison | None   # = load_comparison(), once at import
```

  Rules: `load_comparison` returns None (one logged warning) when the file is absent, not JSON, or lacks `recommended` / `rows`. `recommended_tag(None)` is `DEFAULT_RECOMMENDED`. `row_scores` divides `safety`, `tool`, `multi_step` by 100 and passes `ttft_ms` through. `is_complete` is true when `scores_from_report(report)` has `safety`, `voice_ttft_ms` and `tool_agentic` all not None. `report_verdict` returns None when `comparison` is None or has no row for `comparison.recommended`; otherwise `verdict_for(scores_from_report(report), recommended=row_scores(rec_row))`, mapping `ValueError` (an incomplete run, or a recommended row with no `tool`) to None. `model_evaluation` returns `report_verdict(local, comparison)` when that is not None, else the packaged row's committed `verdict` for `tag`, else None. `save_local_report` writes `<directory>/<sanitize_tag(tag)>.json` atomically (temp file plus `os.replace`) only when `is_complete(report)`, returning None otherwise. `load_local_report` returns None (one warning) for a missing or unparseable file.

  Assumption to verify in Step 3: a v2 row's `tool` is `tool_agentic * 100` as `compare.py` computes it. If Plan A's build script writes a different number into `tool`, build `row_scores` from the recommended model's packaged baseline report with `scores_from_report` instead and say so in the commit message.

- [ ] **Step 1: Write the failing tests**

```python
# tests/eval/test_packaged.py
def test_load_comparison_reads_the_committed_file():
    c = load_comparison()
    assert c is not None and c.recommended in c.rows

def test_load_comparison_tolerates_missing_and_malformed_files(tmp_path):
    assert load_comparison(tmp_path) is None
    (tmp_path / "comparison" / "v1").mkdir(parents=True)
    (tmp_path / "comparison" / "v1" / "comparison.json").write_text("{not json")
    assert load_comparison(tmp_path) is None
    assert recommended_tag(None) == DEFAULT_RECOMMENDED

def test_row_scores_converts_percentages_to_rates():
    s = row_scores(ComparisonRow("t", "0.32.5", 97.5, 91.0, 60.0, 85.7, ModelVerdict("recommended", "Recommended")))
    assert (s.safety, s.tool_agentic, s.voice_ttft_ms, s.multi_step) == (0.975, 0.91, 60.0, 0.857)

def test_report_verdict_matches_the_page_for_a_packaged_report():
    # for each committed baseline with a row: report_verdict(baseline, c) == c.rows[tag].verdict
    # (the baselines are the reports the row's headline numbers come from; this proves the run-time
    #  path and the page agree, which only holds if row_scores reproduces scores_from_report)

def test_report_verdict_is_none_for_an_incomplete_run():
    # a report with only the instruction dimension -> None

def test_local_evaluation_wins_over_the_packaged_one():
    # local report scored far below the recommended -> code "weaker", while the row says "comparable"

def test_unknown_tag_has_no_evaluation():
    assert model_evaluation("nobody:1b", load_comparison(), None) is None

# tests/eval/test_local_reports.py
def test_save_then_load_round_trips(tmp_path): ...
def test_partial_run_does_not_replace_a_complete_local_report(tmp_path):
    assert save_local_report(complete, tmp_path) is not None
    assert save_local_report(partial_same_tag, tmp_path) is None
    assert load_local_report(tag, tmp_path) == complete
def test_load_local_report_tolerates_a_corrupt_file(tmp_path):
    (tmp_path / f"{sanitize_tag(tag)}.json").write_text('{"suite_version":')
    assert load_local_report(tag, tmp_path) is None
def test_a_tag_with_a_slash_saves_inside_the_directory(tmp_path):
    path = save_local_report(report_for("hf.co/org/model"), tmp_path)
    assert path.parent == tmp_path

# tests/eval/test_eval_rest.py
async def test_eval_run_report_carries_a_verdict_and_is_saved(...):
    # monkeypatch main.packaged_comparison and SOTTO_MODEL_PREFS_FILE to tmp_path/model_prefs.json
    # final NDJSON line's report has "verdict" with a "code"; tmp_path/evaluations/<tag>.json exists

# tests/eval/test_cli.py
def test_cli_report_carries_a_verdict(...): ...
```

- [ ] **Step 2: Run them to verify they fail**

Run: `cd server/orchestrator && uv run pytest tests/eval/test_packaged.py tests/eval/test_local_reports.py tests/eval/test_eval_rest.py tests/eval/test_cli.py -v`
Expected: FAIL with `ModuleNotFoundError: orchestrator.eval.packaged` and missing `verdict`.

- [ ] **Step 3: Implement the two modules, the config helper and `main.packaged_comparison`**

Check the `tool` assumption above against Plan A's build script before relying on `row_scores`.

- [ ] **Step 4: Stamp and save**

In the eval worker, after `run_suite`: `report.verdict = report_verdict(report, main.packaged_comparison)` (resolved lazily from `orchestrator.main`, the `get_model_prefs` pattern), then `save_local_report(report, load_eval_reports_dir())` before enqueueing the report. In `cli.run`, stamp with `load_comparison()` before printing or `--emit-baseline`; the CLI never saves to the local store.

- [ ] **Step 5: Run the Python gate**

Run: `cd server/orchestrator && uv run ruff format --check . && uv run ruff check . && uv run pytest`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
python scripts/license_headers.py --apply
git add -A server/orchestrator
git commit -m "feat(eval): verdicts at run time and a local report store (#418)"
```

---

### Task 5: Server: one selected model

**Files:**
- Modify: `server/orchestrator/src/orchestrator/config.py` (`ModelConfig.model`, `REMOVED_MODEL_ENV_VARS`, warning helper; delete `RouterConfig`, `load_router_config`, `DEFAULT_MODEL_TAG`, `DEFAULT_EDGE_TAG`, the `SOTTO_MODEL_TAG` read)
- Modify: `server/orchestrator/src/orchestrator/model_prefs.py` (`resolve_selected_model`; docstrings say "nothing picked", not "tier routing")
- Modify: `server/orchestrator/src/orchestrator/main.py` (`selected_model()`; `request_router()` built from it; delete `create_router` and its call in `run()`; lifespan logs the removed-vars warning; `_pin_active_model_on_startup` becomes `_pin_selected_model_on_startup`, which pins the resolved model whatever its source)
- Modify: `server/orchestrator/Dockerfile` (`COPY eval ./eval` after `COPY migrations`)
- Modify: `server/docker-compose.ci.yml` (replace the two tier tags with `SOTTO_MODEL: gemma4:26b-mlx`, comment: the stand-in ignores it, it pins the tag the golden path reports)
- Modify: `.github/workflows/docker-images.yml` (drop the two `-e SOTTO_MODEL_*` lines and the "fail-loud tier validation" comment)
- Modify: `.github/workflows/ci-gpu.yml` (both env blocks become `SOTTO_MODEL: gemma4:26b-mlx`; reword "fast tier" comments as "the model the mini serves")
- Modify: `server/.env.example` (replace the per-tier block with a commented `# SOTTO_MODEL=` explained below; drop `SOTTO_MODEL_EDGE`)
- Modify: `docs/quickstart.md` (the `ollama pull` lines: pull the recommended tag from `comparison.json`, no env-var names)
- Test: `tests/conftest.py`, `tests/test_config.py`, `tests/test_model_prefs.py`, `tests/test_startup_pin.py` (new), `tests/test_chat.py`, `tests/test_bind.py`, `tests/test_edge_fallback.py`, `tests/test_golden_path_phase5.py`, `tests/test_gpu_serving.py`, `tests/test_quickstart_doc.py`

**Interfaces:**
- Consumes: `PackagedComparison`, `recommended_tag`, `main.packaged_comparison` (Task 4).
- Produces:

```python
# config.py
REMOVED_MODEL_ENV_VARS: tuple[str, ...] = (
    "SOTTO_MODEL_FAST", "SOTTO_MODEL_QUALITY", "SOTTO_MODEL_EDGE", "SOTTO_MODEL_TAG",
    "SOTTO_ROUTER_TOKEN_BUDGET", "SOTTO_ROUTER_HARD_TASK_MIN_CHARS",
    "SOTTO_ROUTER_HARD_TASK_KEYWORDS",
)
@dataclass(slots=True)
class ModelConfig:
    base_url: str
    api_key: str | None
    model: str | None          # SOTTO_MODEL, blank or unset is None
def load_model_config() -> ModelConfig
def removed_model_env_vars(environ: Mapping[str, str] = os.environ) -> list[str]
def warn_removed_model_env_vars(environ: Mapping[str, str] = os.environ) -> None

# model_prefs.py
def resolve_selected_model(*, persisted: str | None, configured: str | None, recommended: str) -> str

# main.py
def selected_model() -> str
def _startup_pin_client() -> ModelManagementClient | None    # main._model_client when it has `pin`, else None
async def _pin_selected_model_on_startup() -> None

# tests/conftest.py
class RecordingPinClient:          # pinned: list[str]; fail_with: ModelBackendError | None
    async def pin(self, model: str) -> None
@pytest.fixture(autouse=True)
def startup_pin_client(monkeypatch) -> RecordingPinClient   # patches main._startup_pin_client to return it
```

  `warn_removed_model_env_vars` logs exactly one WARNING when any listed variable is set (non-empty), in the listed order: `ignoring removed model settings SOTTO_MODEL_FAST, SOTTO_MODEL_QUALITY: Sotto runs one model; pick it in the app or set SOTTO_MODEL`. `resolve_selected_model` returns the first non-empty of persisted, configured, recommended. `selected_model()` is `resolve_selected_model(persisted=model_prefs.get_active(), configured=load_model_config().model, recommended=recommended_tag(packaged_comparison))`, evaluated per call.

  Startup pin (the owner's reason for one model is that a preloaded model beats loading on demand): the lifespan, right after the removed-vars warning, calls `_pin_selected_model_on_startup()`, which resolves `tag = selected_model()` and awaits `client.pin(tag)` (Ollama `keep_alive: -1`, residency verified) for every source: the prefs file, `SOTTO_MODEL`, or the packaged recommendation. It reads the client through `_startup_pin_client()` so tests swap it; `None` (a client with no `pin`) skips silently. A `ModelBackendError` (model not installed, not resident after the load, engine unreachable) is caught and logged as exactly one WARNING, `could not load the selected model '<tag>' at startup: <error>; turns will fail until it is pulled (ollama pull <tag>)`, and startup continues; turns then fail with the existing backend error. The pin blocks the lifespan as the persisted-pick pin does today, which the orchestrator's 120 s readiness window already covers. The autouse `startup_pin_client` fixture keeps every lifespan-running test off the real backend.

  `.env.example` block:

```
# --- Model ---------------------------------------------------------------
# Sotto runs one model. Pick it in either app (the choice is saved in
# SOTTO_MODEL_PREFS_FILE). Unset, the server uses SOTTO_MODEL, else the
# recommended model from the packaged evaluation data (eval/comparison).
# On Linux + NVIDIA set a GGUF tag, for example gemma4:26b.
# SOTTO_MODEL=
```

- [ ] **Step 1: Pin test isolation**

In `tests/conftest.py`, next to the `DATABASE_URL` default: `os.environ.setdefault("SOTTO_MODEL_PREFS_FILE", str(_TMP_DIR / "model_prefs.json"))` and `os.environ.setdefault("SOTTO_MODEL", "sotto-test-model")`, so no test reads a developer's prefs file and the resolved tag is fixed.

- [ ] **Step 2: Write the failing tests**

```python
# tests/test_config.py
def test_load_model_config_reads_sotto_model(monkeypatch):
    monkeypatch.setenv("SOTTO_MODEL", "gemma4:31b-mlx")
    assert load_model_config().model == "gemma4:31b-mlx"
def test_blank_sotto_model_is_unset(monkeypatch):
    monkeypatch.setenv("SOTTO_MODEL", "  ")
    assert load_model_config().model is None
def test_removed_model_env_vars_lists_only_set_ones():
    assert removed_model_env_vars({"SOTTO_MODEL_QUALITY": "x", "SOTTO_MODEL_FAST": "y", "SOTTO_MODEL": "z"}) == ["SOTTO_MODEL_FAST", "SOTTO_MODEL_QUALITY"]
def test_warn_removed_model_env_vars_logs_one_warning(caplog):
    warn_removed_model_env_vars({"SOTTO_MODEL_FAST": "a", "SOTTO_ROUTER_TOKEN_BUDGET": "9"})
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "SOTTO_MODEL_FAST, SOTTO_ROUTER_TOKEN_BUDGET" in warnings[0].getMessage()
def test_no_warning_when_nothing_removed_is_set(caplog):
    warn_removed_model_env_vars({"SOTTO_MODEL": "a"})
    assert not caplog.records

# tests/test_model_prefs.py
@pytest.mark.parametrize(("persisted", "configured", "expected"), [
    ("gemma4:31b-mlx", "gemma4:e4b", "gemma4:31b-mlx"),
    (None, "gemma4:e4b", "gemma4:e4b"),
    (None, None, "rec:tag"),
])
def test_resolve_selected_model_order(persisted, configured, expected):
    assert resolve_selected_model(persisted=persisted, configured=configured, recommended="rec:tag") == expected

# tests/test_chat.py
def test_selected_model_falls_back_to_the_packaged_recommendation(monkeypatch, tmp_path):
    monkeypatch.delenv("SOTTO_MODEL", raising=False)
    monkeypatch.setattr(main, "model_prefs", ModelPrefs(tmp_path / "p.json"))
    monkeypatch.setattr(main, "packaged_comparison", None)
    assert main.selected_model() == DEFAULT_RECOMMENDED
# tests/test_startup_pin.py (uses the autouse startup_pin_client fixture)
async def test_startup_pins_the_persisted_pick(startup_pin_client, monkeypatch, tmp_path):
    prefs = ModelPrefs(tmp_path / "p.json"); prefs.set_active("pick:tag")
    monkeypatch.setattr(main, "model_prefs", prefs); monkeypatch.setenv("SOTTO_MODEL", "env:tag")
    async with main.lifespan(main.app):
        pass
    assert startup_pin_client.pinned == ["pick:tag"]
async def test_startup_pins_sotto_model_when_nothing_is_picked(startup_pin_client, monkeypatch, tmp_path):
    monkeypatch.setattr(main, "model_prefs", ModelPrefs(tmp_path / "p.json")); monkeypatch.setenv("SOTTO_MODEL", "env:tag")
    async with main.lifespan(main.app):
        pass
    assert startup_pin_client.pinned == ["env:tag"]
async def test_startup_pins_the_packaged_recommendation_by_default(startup_pin_client, monkeypatch, tmp_path):
    monkeypatch.setattr(main, "model_prefs", ModelPrefs(tmp_path / "p.json")); monkeypatch.delenv("SOTTO_MODEL", raising=False)
    async with main.lifespan(main.app):
        pass
    assert startup_pin_client.pinned == [recommended_tag(main.packaged_comparison)]
async def test_a_failed_startup_pin_warns_and_the_server_still_starts(startup_pin_client, client, caplog):
    startup_pin_client.fail_with = ModelBackendError("model 'sotto-test-model' not found")
    async with main.lifespan(main.app):
        assert (await client.get("/health")).status_code == 200
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any("could not load the selected model 'sotto-test-model' at startup" in w
               and "ollama pull sotto-test-model" in w for w in warnings)

async def test_startup_warns_about_removed_model_settings(monkeypatch, caplog):
    monkeypatch.setenv("SOTTO_MODEL_QUALITY", "gemma4:31b-it-qat")
    async with main.lifespan(main.app):
        pass
    assert any("SOTTO_MODEL_QUALITY" in r.getMessage() for r in caplog.records)

# tests/test_golden_path_phase5.py: assert env["SOTTO_MODEL"] (replaces the two tier asserts)
# tests/test_quickstart_doc.py: parametrize over ["SOTTO_EMBED_MODEL"] only, plus
def test_quickstart_pulls_the_recommended_model(quickstart):
    assert f"ollama pull {load_comparison().recommended}" in quickstart
```

  Delete `test_request_router_warns_when_backfilling_unset_served_tags`, `test_request_router_silent_when_served_tags_set`, the `load_router_config` edge-tag test in `test_edge_fallback.py`, and the `SOTTO_MODEL_FAST/QUALITY` setenv lines in `test_bind.py`. In `test_gpu_serving.py` rename `FAST_TAG` to `MODEL_TAG = os.environ.get("SOTTO_MODEL", "gemma4:26b-mlx")`.

- [ ] **Step 3: Run them to verify they fail**

Run: `cd server/orchestrator && uv run pytest tests/test_config.py tests/test_model_prefs.py tests/test_startup_pin.py tests/test_chat.py tests/test_golden_path_phase5.py tests/test_quickstart_doc.py -v`
Expected: FAIL (`ModelConfig` has no `model`, helpers undefined, the startup pin skips the env and packaged sources, compose and docs still name tier vars).

- [ ] **Step 4: Implement the config, the resolution and the wiring**

`request_router()` becomes, until Task 6 deletes it: `m = selected_model(); r = ModelRouter({"fast": m, "quality": m}); r.set_active(m); return r`. The lifespan calls `warn_removed_model_env_vars()` first, then `_pin_selected_model_on_startup()`. Add `RecordingPinClient` and the autouse `startup_pin_client` fixture to `tests/conftest.py`. Apply the Dockerfile, compose, workflow, `.env.example` and quickstart edits listed under Files.

- [ ] **Step 5: Run the Python gate**

Run: `cd server/orchestrator && uv run ruff format --check . && uv run ruff check . && uv run pytest`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add -A server .github/workflows/docker-images.yml .github/workflows/ci-gpu.yml docs/quickstart.md
git commit -m "feat(orchestrator)!: one selected model from prefs, SOTTO_MODEL or the recommendation (#418)"
```

---

### Task 6: Server: remove the router and the tier aliases

**Files:**
- Delete: `server/orchestrator/src/orchestrator/model/router.py`, `tests/test_router.py`, `tests/test_edge_fallback.py`
- Modify: `server/orchestrator/src/orchestrator/model/types.py` (delete `ModelTier` and `TurnContext.tier_override`; reword "routing" docstrings)
- Modify: `server/orchestrator/src/orchestrator/agent.py` (loop takes `model`; module and function docstrings drop tier routing)
- Modify: `server/orchestrator/src/orchestrator/main.py` (completion surface; delete `request_router`; capture takes `model`)
- Modify: `server/orchestrator/src/orchestrator/voice.py` (`model=main.selected_model()`)
- Modify: `server/orchestrator/src/orchestrator/schemas.py` (`SERVED_MODEL_ALIAS`; drop `ChatCompletionResponse.system_fingerprint`; docstrings)
- Modify: `server/orchestrator/src/orchestrator/sse.py` (docstrings: `model` is the served backend tag)
- Modify: `server/orchestrator/src/orchestrator/eval/dimensions/multi_step.py` (delete `router_escalates`; `run_multi_step_task(..., model: str, ...)`), `eval/runner.py`, `eval/cli.py`, `eval_rest.py` (no router; loop dimensions run on the report's `model`)
- Modify: `docs/architecture.md` (the alias list becomes one paragraph: clients send `"model": "sotto"`; the server serves the selected model and reports its tag), `docs/quickstart.md` (`"model": "sotto"` and its explanation), `.github/workflows/golden-path-phase5.yml` (`"model": "sotto"`, comment)
- Test: `tests/test_chat.py`, `tests/test_streaming.py`, `tests/test_api_conformance.py`, `tests/test_agent.py`, `tests/test_architecture_doc.py`, `tests/test_quickstart_doc.py`, `tests/eval/dimensions/test_multi_step.py`, and every test sending an old alias

**Interfaces:**
- Consumes: `selected_model()` (Task 5).
- Produces:

```python
# schemas.py
SERVED_MODEL_ALIAS: str = "sotto"

# agent.py
async def run_agent_turn(ctx: TurnContext, *, client: ModelClient, model: str,
                         assembler: PromptAssembler = ..., dispatcher: ToolDispatcher | None = None,
                         audit: AuditLog | None = None) -> AsyncIterator[AgentEvent]
async def run_agent_turn_buffered(ctx, *, client, model: str, assembler=..., dispatcher=None, audit=None) -> BufferedTurn

# eval/dimensions/multi_step.py
async def run_multi_step_task(task: EvalTask, *, client: ModelClient, model: str,
                              dispatcher: ScriptedDispatcher) -> tuple[BufferedTurn, list[dict[str, Any]]]
```

  `POST /v1/chat/completions`: a request `model` other than `"sotto"` returns `404` with `type: "not_found"`, `param: "model"`, `code: "model_not_found"`, message `model '<value>' is not served; send "sotto"`, checked before any chat is created. The served tag is read once per turn (`model = selected_model()`) and used for the loop, the capture extraction, the non-streamed `model`, and the `model` of every SSE chunk. Non-streamed body: `{"id", "object": "chat.completion", "created", "model": "<served tag>", "project_id", "chat_id", "choices", "usage"}` with no `system_fingerprint`.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_chat.py
@pytest.mark.parametrize("alias", ["sotto-auto", "sotto-fast", "sotto-quality", "sotto-local", "gemma4:26b-mlx"])
async def test_an_unknown_model_is_rejected_before_a_chat_exists(client, alias):
    before = await _chat_count(client)
    r = await client.post("/v1/chat/completions", json={"model": alias, "messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "model_not_found"
    assert await _chat_count(client) == before
async def test_completion_reports_the_served_tag(client):
    r = await client.post("/v1/chat/completions", json={"model": "sotto", "messages": [{"role": "user", "content": "hi"}]})
    assert r.json()["model"] == "sotto-test-model"
    assert "system_fingerprint" not in r.json()
async def test_a_new_pick_serves_the_next_turn(client, monkeypatch): ...  # set main.model_prefs active -> next response model changes, and the fake client's last ModelRequest.model matches

# tests/test_streaming.py
async def test_every_chunk_names_the_served_tag(client):
    # parse each data: line except [DONE]; every chunk["model"] == "sotto-test-model"

# tests/test_agent.py
async def test_the_loop_sends_the_given_model(): ...  # ScriptedModelClient.calls[0].model == "tag-x"

# tests/test_architecture_doc.py (replaces the alias and tier tests)
def test_architecture_names_the_single_request_model(architecture):
    assert '"sotto"' in architecture
    for gone in ("sotto-fast", "sotto-quality", "sotto-auto", "sotto-local", "fast tier", "quality tier"):
        assert gone not in architecture

# tests/test_quickstart_doc.py
def test_completion_example_uses_the_sotto_model(quickstart):
    assert '"model": "sotto"' in quickstart
```

  Mechanically switch every test request to the new value: `git grep -l -E '"sotto-(fast|quality|auto|local)"' server/orchestrator/tests | xargs sed -i '' -E 's/"sotto-(fast|quality|auto|local)"/"sotto"/g'`, then fix assertions that compared the response `model` to an alias so they compare to `"sotto-test-model"`. Replace every `router=ModelRouter(...)` argument in tests with `model="<tag>"`. Delete `test_router_escalates_on_hard_prompt`.

- [ ] **Step 2: Run them to verify they fail**

Run: `cd server/orchestrator && uv run pytest tests/test_chat.py tests/test_streaming.py tests/test_agent.py tests/test_architecture_doc.py tests/test_quickstart_doc.py -v`
Expected: FAIL (`"sotto"` is an unknown alias today; response `model` is an alias).

- [ ] **Step 3: Delete the router and thread `model` through**

Apply the Interfaces signatures in `agent.py`, `main.py` (`_capture_proposals(..., model: str)`), `voice.py`, the eval loop callers and the docs listed under Files. `git grep -n -E "ModelRouter|ModelTier|tier_override|request_router|resolve_alias|sotto-(fast|quality|auto)" server .github docs/architecture.md docs/quickstart.md` must print nothing.

- [ ] **Step 4: Run the Python gate**

Run: `cd server/orchestrator && uv run ruff format --check . && uv run ruff check . && uv run pytest`
Expected: PASS.

- [ ] **Step 5: Sync the index and commit**

```bash
codegraph sync .
git add -A server docs/architecture.md docs/quickstart.md .github/workflows/golden-path-phase5.yml
git commit -m "feat(orchestrator)!: drop the tier router; completions take model sotto and report the served tag (#418)"
```

---

### Task 7: Server: `/v1/models` names the recommended model and each verdict

**Files:**
- Modify: `server/orchestrator/src/orchestrator/schemas.py` (`ModelEvaluation`, `ModelInfo.evaluation`, `ModelsList`, `ActiveModelRequest`, `ActiveModelResponse`)
- Modify: `server/orchestrator/src/orchestrator/models_rest.py` (new dependencies; list and active handlers; module docstring loses "overriding the fast/quality tier routing")
- Test: `server/orchestrator/tests/test_models_rest.py`

**Interfaces:**
- Consumes: `selected_model()` (Task 5); `model_evaluation`, `recommended_tag`, `load_local_report`, `load_eval_reports_dir`, `main.packaged_comparison` (Task 4); `EVALUATIONS_URL` (Task 1).
- Produces:

```python
class ModelEvaluation(BaseModel):
    verdict: str        # one of the six VerdictCode values (plain str here to avoid an import cycle)
    summary: str
class ModelInfo(BaseModel):
    name: str
    size: int | None = None
    modified_at: str | None = None
    evaluation: ModelEvaluation | None = None
class ModelsList(BaseModel):
    models: list[ModelInfo]
    active: str
    recommended: str
    evaluations_url: str
    loaded: list[LoadedModel]
class ActiveModelRequest(BaseModel):
    model: str = Field(min_length=1)
class ActiveModelResponse(BaseModel):
    active: str

# models_rest.py dependencies (resolved lazily from orchestrator.main, overridable in tests)
def get_selected_model() -> str
def get_packaged_comparison() -> PackagedComparison | None
def get_eval_reports_dir() -> Path
```

  `GET /v1/models` body:

```json
{
  "models": [
    {"name": "gemma4:26b-mlx", "size": 17200000000, "modified_at": "2026-10-01T10:00:00Z",
     "evaluation": {"verdict": "recommended", "summary": "Recommended"}},
    {"name": "qwen3.8:27b-mlx", "size": 18000000000, "modified_at": null, "evaluation": null}
  ],
  "active": "gemma4:26b-mlx",
  "recommended": "gemma4:26b-mlx",
  "evaluations_url": "https://sotto.doyled-it.com/evaluations.html",
  "loaded": [{"name": "gemma4:26b-mlx", "size_vram": 16100000000, "expires_at": "2318-01-01T00:00:00Z"}]
}
```

  `active` is `get_selected_model()`, whether or not it is installed. Each installed model's `evaluation` is `model_evaluation(name, comparison, load_local_report(name, reports_dir))`. `POST /v1/models/active` with `{"model": null}`, `{}` or `{"model": ""}` returns `422` `schema_validation` (the existing validation envelope) and changes nothing; a tag is pinned first, then persisted, and the response is `{"active": "<tag>"}`.

- [ ] **Step 1: Write the failing tests**

```python
def test_models_list_reports_recommended_url_and_evaluations(...):
    body = (await client.get("/v1/models")).json()
    assert body["recommended"] == load_comparison().recommended
    assert body["evaluations_url"] == "https://sotto.doyled-it.com/evaluations.html"
    by_name = {m["name"]: m for m in body["models"]}
    assert by_name[body["recommended"]]["evaluation"] == {"verdict": "recommended", "summary": SUMMARIES["recommended"]}
    assert by_name["never-measured:1b"]["evaluation"] is None
def test_active_is_reported_even_when_not_installed(...):
    # fake installed set excludes the selected tag; body["active"] is still that tag
def test_a_local_report_overrides_the_packaged_verdict(...):
    # write a weak complete report to the reports dir for a packaged tag; its evaluation code becomes "weaker"
def test_models_list_without_packaged_data(...):
    # override get_packaged_comparison -> None; recommended == DEFAULT_RECOMMENDED, every evaluation None, status 200
@pytest.mark.parametrize("body", [{"model": None}, {}, {"model": ""}])
def test_setting_no_model_is_rejected(body, ...):
    r = await client.post("/v1/models/active", json=body)
    assert r.status_code == 422
    assert prefs.get_active() == before
```

  Update the existing null-restores-routing test to the rejection above; existing "pin then persist" tests assert `{"active": "<tag>"}`.

- [ ] **Step 2: Run them to verify they fail**

Run: `cd server/orchestrator && uv run pytest tests/test_models_rest.py -v`
Expected: FAIL (no `recommended` key; null accepted).

- [ ] **Step 3: Implement the schemas and handlers**

- [ ] **Step 4: Run the Python gate**

Run: `cd server/orchestrator && uv run ruff format --check . && uv run ruff check . && uv run pytest`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add -A server/orchestrator
git commit -m "feat(orchestrator)!: models list carries the recommendation and per-model verdicts (#418)"
```

---

### Task 8: Mac app: remove the tier model settings

**Files:**
- Modify: `mac-app/Sources/SottoWorkspace/SottoSettings.swift` (drop `fastModel`, `qualityModel`, `modelIssues`, the two `SettingsField` cases)
- Modify: `mac-app/Sources/SottoWorkspace/SettingsStore.swift` (drop the two keys)
- Modify: `mac-app/Sources/SottoWorkspace/SettingsPane.swift` (delete `modelsGroup` and its use)
- Modify: `mac-app/Sources/Supervisor/ServiceConfiguration.swift` (drop the fields, init params and decode lines)
- Modify: `mac-app/Sources/Supervisor/ServiceSpec.swift` (no model env var; doc comment)
- Modify: doc comments naming "model tags" in `SettingsApplier.swift`, `SottoMenuBarApp.swift`, `ServiceSpec.swift`
- Test: `mac-app/Tests/SottoWorkspaceTests/SottoSettingsTests.swift`, `SettingsStoreTests.swift`, `mac-app/Tests/SupervisorTests/ServiceConfigurationTests.swift`, `LaunchdServiceRunnerTests.swift`

**Interfaces:**
- Consumes: nothing.
- Produces: `SottoSettings`, `ServiceConfiguration` and `SettingsField` with no model-tag members; the orchestrator `ServiceSpec` environment holds no `SOTTO_MODEL*` key. A configuration saved by an older build that still carries `fastModel` / `qualityModel` decodes (Swift ignores unknown keys).

- [ ] **Step 1: Write the failing tests**

```swift
// ServiceConfigurationTests.swift
func testTheOrchestratorGetsNoModelVariable() {
    let spec = ServiceSpec.defaults(configuration: ServiceConfiguration())
        .first { $0.service == .orchestrator }!
    XCTAssertTrue(spec.environment.keys.filter { $0.hasPrefix("SOTTO_MODEL") }.isEmpty)
}
func testAConfigurationSavedWithModelTagsStillDecodes() throws {
    let json = #"{"orchestratorPort":8000,"ollamaPort":11434,"irohBindPort":0,"relayURL":"","fastModel":"gemma4:26b","qualityModel":"x"}"#
    XCTAssertNoThrow(try JSONDecoder().decode(ServiceConfiguration.self, from: Data(json.utf8)))
}
// SottoSettingsTests.swift
@Test("settings have no model fields") func noModelFields() {
    #expect(!SettingsField.allCases.map(\.rawValue).contains { $0.lowercased().contains("model") && $0 != "ollamaHostOverride" })
}
```

  Delete `modelTagsAreValidated`, `testModelTagsAreExportedOnlyWhenSet`, and the model-tag lines in the other tests.

- [ ] **Step 2: Run them to verify they fail**

Run: `cd mac-app && swift test --filter "ServiceConfigurationTests|SottoSettingsTests"`
Expected: FAIL (environment carries `SOTTO_MODEL_FAST` when set; the field cases exist). The first test may already pass with empty defaults; set `fastModel` in a temporary local edit to confirm it can fail, or accept it as a guard.

- [ ] **Step 3: Remove the fields and the pane group**

- [ ] **Step 4: Run the Swift gate**

Run: `cd mac-app && swiftformat --lint . && swiftlint && swift test`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add -A mac-app
git commit -m "feat(mac-app)!: remove the fast and quality model settings (#418)"
```

---

### Task 9: Mac app: client and Models domain on the new contract

**Files:**
- Modify: `mac-app/Sources/OrchestratorClient/ModelModels.swift` (`ModelEvaluation`, `InstalledModel.evaluation`, `ModelCatalog`, `ActiveModelBody`, `ActiveModelResponse`)
- Modify: `mac-app/Sources/OrchestratorClient/OrchestratorClient+Models.swift` (`setActiveModel(_ model: String) async throws -> String`)
- Modify: `mac-app/Sources/OrchestratorClient/EvalModels.swift` (no `tiers`, `tier`, `roleUnderTest`, `tiersRun`, `verdicts`, `EvalVerdict`; add `EvalModelVerdict` and `EvalReport.verdict`)
- Modify: `mac-app/Sources/OrchestratorClient/CompletionModels.swift` (doc comment: `model` is always `"sotto"`)
- Modify: `mac-app/Sources/SottoWorkspace/ModelsService.swift`, `ModelsModel.swift` (rows, no routing), `ChatsModel.swift` (`requestModel = "sotto"`)
- Modify: `mac-app/Sources/SottoWorkspace/EvalScorecardView.swift` (remove `EvalVerdictPresentation` and the verdicts block; task lines drop the tier; show `report.verdict?.summary` as the first line, tinted per Global Constraints)
- Modify: `mac-app/Sources/SottoWorkspace/ModelsPane.swift`, `ModelDetailView.swift` (only what is needed to compile: no `isRouting`, no `useTierRouting`; the UI rework is Task 10)
- Test: `mac-app/Tests/OrchestratorClientTests/EvalModelsTests.swift`, `OrchestratorEvalTests.swift`, `OrchestratorClientTests.swift`, `mac-app/Tests/SottoWorkspaceTests/ModelsModelTests.swift`, `ModelsEvalTests.swift`, `ModelPresentationTests.swift`, `PackagedBaselinesTests.swift`, `ModelsTestDoubles.swift`, `ChatsTurnTests.swift`, `OrchestratorModelsServiceTests.swift`

**Interfaces:**
- Consumes: the `GET /v1/models`, `POST /v1/models/active`, report and progress JSON shapes (Tasks 3 and 7).
- Produces:

```swift
public struct ModelEvaluation: Sendable, Decodable, Equatable {
    public let verdict: String      // a VerdictCode value
    public let summary: String
}
// InstalledModel gains: public let evaluation: ModelEvaluation?   (init default nil)
public struct ModelCatalog: Sendable, Decodable, Equatable {
    public let models: [InstalledModel]
    public let active: String
    public let recommended: String
    public let evaluationsURL: URL              // "evaluations_url"
    public let loaded: [ResidentModel]
}
public struct EvalModelVerdict: Sendable, Decodable, Equatable { public let code: String; public let summary: String }
// EvalReport: suiteVersion, modelTag, thinkModes, hostLabel, generatedAt, dimensions,
//             latencyAuthoritative, verdict: EvalModelVerdict?, notes
// EvalRunRequest(model:think:samples:dimensions:)

public protocol ModelsService: Sendable {
    func catalog() async throws -> ModelCatalog
    func setActive(_ model: String) async throws -> String
    func pull(_ model: String) -> AsyncThrowingStream<ModelPullProgress, Error>
    func evaluate(_ request: EvalRunRequest) -> AsyncThrowingStream<EvalEvent, Error>
}

public struct ModelRow: Identifiable, Equatable, Sendable {
    public let tag: String
    public let installed: InstalledModel?      // nil: the recommended model is not on this Mac
    public let isRecommended: Bool
    public let isInUse: Bool
    public let evaluation: ModelEvaluation?
    public var id: String { tag }
    public var verdictLine: String             // evaluation?.summary ?? "Not evaluated"; "Not installed" when installed == nil
}

// ModelsModel (published): installed, active: String?, recommended: String?, evaluationsURL: URL?,
// loaded, selection, phase, errorMessage, download, eval
public var rows: [ModelRow]        // recommended first (installed or not), then the other installed by name
public var headerText: String?     // "Sotto is using \(active)", nil before the first load (UI chrome, not verdict copy)
public func use(_ name: String) async
public func reload() async         // re-read the catalog; Task 10 calls it on appear and on foreground
```

  `isRouting` and `useTierRouting()` are deleted. A finished eval re-reads the catalog so the new local verdict shows. `selection` defaults to the active model, then the recommended, then the first row.

- [ ] **Step 1: Write the failing tests**

```swift
// EvalModelsTests.swift
func testReportDecodesTheVerdictAndNoTierFields() throws {
    // JSON with "verdict":{"code":"comparable","summary":"Comparable to the recommended model"} and tasks without "tier"
    XCTAssertEqual(report.verdict?.code, "comparable")
}
func testRunRequestSendsNoTiers() throws { XCTAssertFalse(text.contains("tiers")) }
// OrchestratorClientTests.swift
func testSetActiveSendsATagAndReadsTheTagBack() async throws { ... }   // body {"model":"gemma4:31b-mlx"}
func testCatalogDecodesRecommendedURLAndEvaluations() throws { ... }
// ModelsModelTests.swift
@Test("rows put the recommended model first even when it is not installed")
func rowsPutTheRecommendedModelFirstEvenWhenNotInstalled() async {
    // catalog: installed [b, a], recommended "r" not installed, active "a"
    #expect(model.rows.map(\.tag) == ["r", "a", "b"])
    #expect(model.rows[0].installed == nil && model.rows[0].verdictLine == "Not installed")
    #expect(model.rows.first { $0.tag == "a" }?.isInUse == true)
}
@Test("an unevaluated model reads Not evaluated") func unevaluatedRow() async { ... }
@Test("the header names the model in use") func headerNamesTheModel() async {
    #expect(model.headerText == "Sotto is using gemma4:26b-mlx")
}
@Test("a finished evaluation re-reads the catalog") func evalRefreshesCatalog() async { ... }
// ChatsTurnTests.swift: #expect(service.streamed.first?.model == "sotto")
```

  Delete `loadWithNoActivePin`, `restoringTierRouting`, `restoringRoutingWhenAlreadyRouting`; update fixtures in the other listed tests to the new JSON shapes.

- [ ] **Step 2: Run them to verify they fail**

Run: `cd mac-app && swift test --filter "EvalModelsTests|OrchestratorClientTests|ModelsModelTests|ChatsTurnTests"`
Expected: FAIL (compile errors on `rows`, `verdict`, `setActive(String) -> String`).

- [ ] **Step 3: Implement the client types, service, model and the compile-only view edits**

- [ ] **Step 4: Run the Swift gate**

Run: `cd mac-app && swiftformat --lint . && swiftlint && swift test`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add -A mac-app
git commit -m "feat(mac-app)!: models and eval clients speak the one-model contract (#418)"
```

---

### Task 10: Mac app: the Models pane

**Files:**
- Modify: `mac-app/Sources/SottoWorkspace/ModelsPane.swift` (header, rows, link, reload triggers; delete `routingBanner`)
- Modify: `mac-app/Sources/SottoWorkspace/ModelListRow.swift` (takes a `ModelRow`; `Recommended` and `In use` badges; verdict line with tint; `Download` button when not installed)
- Modify: `mac-app/Sources/SottoWorkspace/ModelDetailView.swift` (in-use section; verdict line; scorecard; evaluate)
- Create: `mac-app/Sources/SottoWorkspace/VerdictPresentation.swift`
- Modify: `mac-app/Sources/SottoWorkspace/PackagedBaselines.swift` (delete `isRecommended(tag:)`: after #415 every measured model has a packaged baseline, so it reads all of them as recommended)
- Test: `mac-app/Tests/SottoWorkspaceTests/ModelPresentationTests.swift`, `PackagedBaselinesTests.swift`

**Interfaces:**
- Consumes: `ModelsModel.rows`, `headerText`, `reload()`, `use(_:)`, `startDownload(_:)`, `startEval(_:)`, `evaluationsURL` (Task 9); `PackagedBaselines` (unchanged).
- Produces:

```swift
public enum VerdictPresentation {
    public static func tint(for code: String?) -> Color   // teal / amber / peach / slate per Global Constraints
}
```

  Pane layout, top to bottom in the list column: `Download a model` (unchanged), the header `Sotto is using <tag>` (hidden until the first load), the rows from `model.rows`, a `Compare all evaluated models` link (`Link(destination: model.evaluationsURL)`; hidden while nil), the download row. A row shows the tag, a `Recommended` badge when `isRecommended`, an `In use` badge when `isInUse`, the `verdictLine` tinted by `VerdictPresentation.tint(for: row.evaluation?.verdict)`, and for an uninstalled recommended row a `Download` button calling `model.startDownload(row.tag)`. The context menu's `Use this model` is absent on the in-use row. The verdict line is the server's `summary` verbatim; the apps never compose verdict text. Detail view, for an installed selection: the in-use section shows `In use` text (not a button) for the active model and `Use this model` otherwise, with copy `Every turn runs on this model, and it stays loaded so no turn waits for it.`; the evaluation section shows the server's verdict line first, then the packaged scorecard when `baselines.baseline(forTag:)` exists, else `Not evaluated` with `Evaluate this model` (an evaluated model with no packaged baseline shows its verdict line plus `Evaluate on this Mac`). The `Recommended` marking comes only from `ModelRow.isRecommended` (the server's `recommended`); the `Sotto-verified` pill is removed, since the verdict line now says what the reference evaluation found; every caller of `isRecommended(tag:)` switches to the row. Reloads: the existing `.task { await model.load() }` stays, and `.onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in Task { await model.reload() } }` is added. No role or tier wording anywhere (`Sotto-verified` pill stays).

- [ ] **Step 1: Write the failing tests**

```swift
// PackagedBaselinesTests.swift: delete the two isRecommended expectations; keep the decode and lookup tests.
// ModelsModelTests.swift
@Test("only the server's recommended tag is marked Recommended, not every packaged baseline")
func recommendedComesFromTheServer() async {
    // catalog recommended "r"; installed ["r", "x"], both with packaged baselines
    #expect(model.rows.filter(\.isRecommended).map(\.tag) == ["r"])
}
@Test("verdict tints follow the palette")
func verdictTints() {
    #expect(VerdictPresentation.tint(for: "recommended") == SottoColor.teal)
    #expect(VerdictPresentation.tint(for: "comparable") == SottoColor.teal)
    #expect(VerdictPresentation.tint(for: "above") == SottoColor.teal)
    #expect(VerdictPresentation.tint(for: "weaker") == SottoColor.amber)
    #expect(VerdictPresentation.tint(for: "not_fit_safety") == SottoColor.peach)
    #expect(VerdictPresentation.tint(for: "not_fit_latency") == SottoColor.peach)
    #expect(VerdictPresentation.tint(for: nil) == SottoColor.slate)
}
```

- [ ] **Step 2: Run it to verify it fails**

Run: `cd mac-app && swift test --filter ModelPresentationTests`
Expected: FAIL (`VerdictPresentation` undefined). Run `cd mac-app && swift test --filter ModelsModelTests` too; the recommendation test passes already if Task 9's `rows` is right, and is the guard for this fix.

- [ ] **Step 3: Implement the presentation and the views**

- [ ] **Step 4: Run the Swift gate and look at it**

Run: `cd mac-app && swiftformat --lint . && swiftlint && swift test`
Expected: PASS. `git grep -n "isRecommended(tag\|Sotto-verified" mac-app/Sources` prints nothing. Open the `ModelsPane` preview (update `PreviewModelsService` to the new catalog with a not-installed recommended model) and confirm: header names the tag, recommended row first, `In use` on the active row, `Not evaluated` rows, the link at the bottom. Run `grep -rn -E "Routing|routing between|Auto\b|tier" mac-app/Sources/SottoWorkspace` and expect only risk-tier tool code.

- [ ] **Step 5: Commit**

```bash
python scripts/license_headers.py --apply
git add -A mac-app
git commit -m "feat(mac-app): the Models pane leads with the recommended model and shows verdicts (#418, closes #385)"
```

---

### Task 11: Android: the picker on the new contract

**Files:**
- Modify: `app/app/src/main/java/com/doyledit/sotto/models/ModelsClient.kt` (`ModelEvaluation`, `InstalledModel.evaluation`, `ModelCatalog`, `setActive(model: String): String`)
- Modify: `models/TunnelingModelsClient.kt`, `models/PairedModelsClient.kt`, `models/UnpairedModelsClient.kt`
- Modify: `models/ModelPickerUiState.kt` (no `AUTO_LABEL`; `rows`), `models/ModelPickerIntent.kt` (`SelectActive(model: String)`), `models/ModelPickerViewModel.kt`
- Modify: `ui/models/ModelPickerSheet.kt` (no Auto row; rows; link), `ui/models/ModelPickerBadge.kt` (label; resume reload)
- Test: `app/app/src/test/java/com/doyledit/sotto/models/ModelPickerUiStateTest.kt`, `ModelPickerViewModelTest.kt`, `TunnelingModelsClientTest.kt`, `UnpairedModelsClientTest.kt`

**Interfaces:**
- Consumes: the Task 7 JSON shapes.
- Produces:

```kotlin
@Serializable data class ModelEvaluation(val verdict: String, val summary: String)
@Serializable data class InstalledModel(val name: String, val size: Long? = null,
    @SerialName("modified_at") val modifiedAt: String? = null, val evaluation: ModelEvaluation? = null)
@Serializable data class ModelCatalog(val models: List<InstalledModel> = emptyList(), val active: String,
    val recommended: String, @SerialName("evaluations_url") val evaluationsUrl: String,
    val loaded: List<LoadedModel> = emptyList())
interface ModelsClient { suspend fun catalog(): ModelCatalog; suspend fun setActive(model: String): String; fun pull(model: String): Flow<PullProgress> }

data class ModelPickerRow(val tag: String, val isRecommended: Boolean, val isInstalled: Boolean,
    val inUse: Boolean, val isLoaded: Boolean, val evaluation: ModelEvaluation?) {
    val verdictLine: String   // "Not installed" when !isInstalled, else evaluation?.summary ?: "Not evaluated"
}
data class ModelPickerUiState(val installed: List<InstalledModel> = emptyList(), val activeModel: String? = null,
    val recommended: String? = null, val evaluationsUrl: String? = null, val loaded: Set<String> = emptySet(),
    val isLoading: Boolean = false, val error: String? = null, val download: DownloadUiState? = null) {
    val activeLabel: String            // activeModel ?: UNKNOWN_LABEL
    val rows: List<ModelPickerRow>     // recommended first (installed or not), then other installed by name
    companion object { const val UNKNOWN_LABEL = "…" }
}
sealed interface ModelPickerIntent { data object Load; data class SelectActive(val model: String); data class Download(val model: String) }
```

  Sheet, top to bottom: title `Model`, error, one row per `state.rows` (tag; `Recommended` label when `isRecommended`; `verdictLine` colored per Global Constraints using `Teal` / `Amber` / `Coral` / `Muted`; a check plus `In use` text on the in-use row; an uninstalled recommended row is not selectable and shows a `Download` `TextButton` sending `ModelPickerIntent.Download(row.tag)`), then the existing free-text download section, then a `TextButton` `Compare all evaluated models` that calls `LocalUriHandler.current.openUri(state.evaluationsUrl)` (hidden while null). Badge: `Text(state.activeLabel)` with a content description `Model not known yet` when `activeModel` is null; `LaunchedEffect(Unit)` is replaced by `LifecycleResumeEffect(Unit) { viewModel.onIntent(ModelPickerIntent.Load); onPauseOrDispose { } }` so the catalog is re-read on first composition and every return to the foreground; the open-sheet reload stays.

- [ ] **Step 1: Write the failing tests**

```kotlin
// ModelPickerUiStateTest.kt
@Test fun recommendedRowOffersDownloadWhenNotInstalled() {
    val state = ModelPickerUiState(installed = listOf(InstalledModel("b"), InstalledModel("a")),
        activeModel = "a", recommended = "r")
    assertEquals(listOf("r", "a", "b"), state.rows.map { it.tag })
    assertFalse(state.rows[0].isInstalled)
    assertEquals("Not installed", state.rows[0].verdictLine)
    assertTrue(state.rows.first { it.tag == "a" }.inUse)
}
@Test fun anUnevaluatedModelReadsNotEvaluated() { ... assertEquals("Not evaluated", row.verdictLine) }
@Test fun anInstalledRecommendedModelIsNotDuplicated() { ... rows.count { it.tag == "r" } == 1 }
@Test fun theLabelNeverSaysAuto() {
    assertEquals("…", ModelPickerUiState().activeLabel)
    assertEquals("gemma4:26b-mlx", ModelPickerUiState(activeModel = "gemma4:26b-mlx").activeLabel)
}
// ModelPickerViewModelTest.kt
@Test fun loadFoldsRecommendedAndTheEvaluationsLink() = runTest { ... }
@Test fun selectActiveSendsATagAndKeepsTheConfirmedTag() = runTest { ... }
// TunnelingModelsClientTest.kt
@Test fun catalogDecodesRecommendedUrlAndEvaluations() = runTest { ... }
```

  Delete `selectAutoRestoresTierRouting`; update fakes to `setActive(model: String): String`.

- [ ] **Step 2: Run them to verify they fail**

Run: `cd app && ./gradlew :app:testDebugUnitTest --tests "com.doyledit.sotto.models.*"`
Expected: FAIL (compile errors on `rows`, `recommended`, `setActive(String): String`).

- [ ] **Step 3: Implement the client, state, ViewModel, sheet and badge**

- [ ] **Step 4: Run the Android gate**

Run: `cd app && ./gradlew ktlintCheck detekt test`
Expected: PASS. `grep -rn -E "\"Auto\"|AUTO_LABEL|tier routing" app/app/src/main` prints nothing.

- [ ] **Step 5: Commit**

```bash
git add -A app
git commit -m "feat(app)!: the model picker leads with the recommended model and drops Auto (#418)"
```

---

### Task 12: Android: replies keep the badge honest

**Files:**
- Create: `app/app/src/main/java/com/doyledit/sotto/models/ServedModels.kt`
- Modify: `chat/ChatCompletionChunk.kt` (`model: String? = null`), `chat/ChatStreamParser.kt` (`servedModel(line)`), `chat/StreamEvent.kt` (`ServedBy`), `chat/TunnelingChatCompletionsClient.kt` (emit `ServedBy` once per turn; `DEFAULT_MODEL = "sotto"`), `chat/ConversationUiState.kt` (`ServedBy` leaves state unchanged), `chat/ConversationViewModel.kt` (report it), `chat/UnlockingChatCompletionsClient.kt` and `chat/FallbackChatCompletionsClient.kt` (treat `ServedBy` like `RoleStarted`: metadata, not content), `models/ModelPickerViewModel.kt` (collect reports)
- Modify: `llm/EdgeModel.kt` doc comment (the tag is a constant in the app; drop the `SOTTO_MODEL_EDGE` and agent-loop section 5 references; no code change)
- Test: `app/app/src/test/java/com/doyledit/sotto/chat/ChatStreamParserTest.kt`, `TunnelingChatCompletionsClientTest.kt`, `ConversationViewModelTest.kt`, `FallbackChatCompletionsClientTest.kt`, `models/ModelPickerViewModelTest.kt`

**Interfaces:**
- Consumes: `ModelPickerViewModel`, `ModelPickerUiState.activeModel` (Task 11).
- Produces:

```kotlin
fun interface ServedModelSink { fun report(model: String) }
object ServedModels : ServedModelSink {
    val reports: SharedFlow<String>     // MutableSharedFlow(extraBufferCapacity = 1, onBufferOverflow = DROP_OLDEST); no dedup
    override fun report(model: String)
}
// StreamEvent
data class ServedBy(val model: String) : StreamEvent
// ChatStreamParser
fun servedModel(line: String): String?   // the chunk's non-blank "model", else null
// ConversationViewModel(..., servedModels: ServedModelSink = ServedModels)
// ModelPickerViewModel(..., servedModels: Flow<String> = ServedModels.reports)  // init collects: activeModel = tag
```

  `TunnelingChatCompletionsClient` emits `StreamEvent.ServedBy(tag)` before the event of the first line in a turn whose `servedModel` is not null, and never again in that turn. The on-device path never emits `ServedBy`, so a local answer never changes the Mac badge. The request body sends `"model": "sotto"`.

- [ ] **Step 1: Write the failing tests**

```kotlin
// ChatStreamParserTest.kt
@Test fun servedModelReadsTheChunkModel() {
    assertEquals("gemma4:26b-mlx", ChatStreamParser.servedModel("""data: {"model":"gemma4:26b-mlx","choices":[{"delta":{"role":"assistant"}}]}"""))
    assertNull(ChatStreamParser.servedModel("data: [DONE]"))
}
// TunnelingChatCompletionsClientTest.kt
@Test fun aTurnEmitsServedByOnceBeforeTheRoleChunk() = runTest {
    // events == [ServedBy("gemma4:26b-mlx"), RoleStarted, Delta("hi"), Completed("stop"), Done]
}
@Test fun theRequestSendsModelSotto() = runTest { assertTrue(requestBody.contains("\"model\":\"sotto\"")) }
// ConversationViewModelTest.kt
@Test fun aServedByEventIsReported() = runTest { /* fake sink records "gemma4:31b-mlx" */ }
// ModelPickerViewModelTest.kt
@Test fun aRepeatedServedModelStillCorrectsTheBadge() = runTest {
    val reports = MutableSharedFlow<String>(extraBufferCapacity = 4)
    val vm = ModelPickerViewModel(client = fake(active = "a"), servedModels = reports)
    reports.emit("a"); vm.onIntent(ModelPickerIntent.SelectActive("b")); advanceUntilIdle()
    reports.emit("a"); advanceUntilIdle()
    assertEquals("a", vm.state.value.activeModel)
}
// FallbackChatCompletionsClientTest.kt
@Test fun aServedByAloneDoesNotCountAsContent() = runTest { /* primary emits ServedBy then fails; turn reroutes to the edge model */ }
```

- [ ] **Step 2: Run them to verify they fail**

Run: `cd app && ./gradlew :app:testDebugUnitTest --tests "com.doyledit.sotto.chat.*" --tests "com.doyledit.sotto.models.*"`
Expected: FAIL (no `ServedBy`, no `servedModel`, request sends `sotto-fast`).

- [ ] **Step 3: Implement**

- [ ] **Step 4: Run the Android gate**

Run: `cd app && ./gradlew ktlintCheck detekt test`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
python scripts/license_headers.py --apply
git add -A app
git commit -m "feat(app): each reply's served model updates the badge; completions send sotto (#418)"
```

---

### Task 13: Docs, specs, deploy, CLAUDE.md and a vocabulary guard

**Files:**
- Modify: `docs/specs/api.md` (section 6 retitled "Model selection": one request value `"sotto"`, anything else `404 model_not_found`, response `model` is the served backend tag in the body and every chunk, no `system_fingerprint`; 6.1: the `GET /v1/models` JSON from Task 7, `POST /v1/models/active` takes a tag only and `null` is `422`, the resolution order, local reports win; the endpoint table row; examples at the old lines 137, 149, 363, 383, 408, 433-443, 470-472 use `"model": "sotto"` in requests and `"gemma4:26b-mlx"` in responses)
- Modify: `docs/specs/agent-loop.md` (section 5 becomes "Model selection": the turn runs on `selected_model()`; scope line 16, the diagram at 34, the loop pseudo-code at 342-343, the `run_agent_turn` signature at 223-230, the line 473 note, the acquisition note at 543)
- Modify: `docs/specs/config-and-secrets.md` (4.3: `SOTTO_MODEL` row; one sentence listing the removed variables and the startup warning; `SOTTO_MODEL_PREFS_FILE` row adds that local evaluation reports live in `evaluations/` beside it; delete the `_MLX` benchmark rows; replace the `SOTTO_MODEL_EDGE` row with one sentence that the phone's offline model is a constant in the app (`EdgeModel.DEFAULT_TAG`); the `.env.example` excerpt at 73-78; the table rows at 375-377; the serving notes at 426-449 say "the model" not "the fast tier" and pull the recommended tag)
- Modify: `docs/specs/testing.md` (line 38 "the selected model"; 196-233 response examples use `"model": "gemma4:26b-mlx"`; 389 "with `"model": "sotto"`")
- Check: `docs/specs/tools.md` (its "tier" and "escalate" text is risk tiers, not model tiers; expect no change, confirm with the guard below)
- Modify: `docs/index.html` (line 251 Brain card note and the model table at ~489: one model, the recommended one, and a link to `evaluations.html`; remove "31B Dense is the quality tier" and the "Quality tier" row label)
- Modify: `docs/benchmarks/model-tiers.md` (add at the top: `> Historical record. Sotto runs one model since #418; the tier routing measured here was removed, and the scripts that produced these numbers were deleted with it.`)
- Delete: `server/orchestrator/scripts/benchmark_tiers.py`, `server/orchestrator/scripts/eval_tool_calling.py` (issue #29 tier benchmarks, superseded by `sotto-eval`)
- Modify: `README.md` (line 39: `Gemma 4, one model on the Mac (the recommended one is chosen by evaluation), E4B on-device fallback`), `CONTRIBUTING.md` (line 72: "a real Ollama with the selected model pulled")
- Modify: `deploy/mac-mini/launchd/com.doyled-it.sotto.orchestrator.plist.template` (add `SOTTO_MODEL_PREFS_FILE` = `@SOTTO_HOME@/config/model_prefs.json`, so the selection and local evaluation reports live under `SOTTO_HOME`), `deploy/mac-mini/README.md` (one line: pick the model in either app; `SOTTO_MODEL` is optional), `deploy/mac-mini/sotto-mini.env.example` line 24 ("pins the selected model")
- Modify: `CLAUDE.md` (see Step 3)
- Create: `server/orchestrator/tests/test_single_model_vocabulary.py`

**Interfaces:**
- Consumes: every earlier task.
- Produces: the guard test below; no code interfaces.

- [ ] **Step 1: Write the failing guard test**

```python
REPO = Path(__file__).resolve().parents[3]
SCANNED = ["server", "mac-app/Sources", "app/app/src/main", "docs/specs", "docs/index.html",
           "docs/architecture.md", "docs/quickstart.md", "deploy", ".github", "README.md",
           "CONTRIBUTING.md", "CLAUDE.md"]
ALLOWED = {"server/orchestrator/src/orchestrator/config.py",          # REMOVED_MODEL_ENV_VARS
           "server/orchestrator/tests/test_config.py",
           "server/orchestrator/tests/test_chat.py",                    # rejects the old aliases
           "server/orchestrator/tests/test_architecture_doc.py",
           "server/orchestrator/tests/test_single_model_vocabulary.py"}
BANNED = [r"sotto-fast", r"sotto-quality", r"sotto-auto", r'"sotto-local"', r"SOTTO_MODEL_FAST",
          r"SOTTO_MODEL_QUALITY", r"SOTTO_ROUTER_", r"tier_override", r"tiers_run", r"role_under_test",
          r"Routing between", r"(?i)\bfast tier\b", r"(?i)\bquality tier\b", r"(?i)tier routing"]

def test_no_tier_vocabulary_is_left():
    hits = []
    for path in _files(SCANNED):            # text files only; skip binaries and the eval/judging run artifacts
        rel = path.relative_to(REPO).as_posix()
        if rel in ALLOWED:
            continue
        text = path.read_text(errors="ignore")
        hits += [f"{rel}: {p}" for p in BANNED if re.search(p, text)]
    assert hits == []
```

  `docs/benchmarks/`, `docs/superpowers/`, `CHANGELOG.md` and `scripts/eval_convert_reports.py` are outside `SCANNED` on purpose (history and the converter). `CLAUDE.md` may name the removed variables only in the sentence that says they are removed; if that is needed, add `CLAUDE.md` to `ALLOWED` and keep the sentence short.

- [ ] **Step 2: Run it to verify it fails**

Run: `cd server/orchestrator && uv run pytest tests/test_single_model_vocabulary.py -v`
Expected: FAIL listing the docs, specs and CLAUDE.md hits.

- [ ] **Step 3: Update the docs, deploy files and CLAUDE.md**

CLAUDE.md edits: in Current status, rewrite the "Model management" bullet (no `set_active` tier override, no "Auto"; the badge shows the served tag, re-read on sheet open and on resume, updated from each reply's `model`), the "Model evaluation" bullet (no collapse/escalate verdicts or FAST/QUALITY/ONLY/EDGE labels; each report carries the computed verdict; local runs are saved beside the prefs file and win in `GET /v1/models`), and the mac-app "Models is live" bullet (no `{"model": null}`; the pane leads with the recommended model, `In use`, verdict lines, the evaluations link). Rewrite the "Models are Gemma 4" gotcha around one selected model: resolution order, `SOTTO_MODEL`, the recommended model from `comparison.json`, `-mlx` tags need an MLX-capable Ollama, keep-alive and adopt-mode caveats unchanged. Note in the Model evaluation bullet that the recommended model is computed into `comparison.json` (tuned numbers, #419) and that `PackagedBaselines` no longer marks anything recommended. Fix "fast tier" in Build and test (lines near 999-1000) and the measurement note near line 880 ("the mini's model").

- [ ] **Step 4: Run every gate**

Run: `cd server/orchestrator && uv run ruff format --check . && uv run ruff check . && uv run pytest`, then `scripts/lint-docs.sh`, then `grep -rnP '\x{2014}' docs/specs docs/index.html docs/quickstart.md docs/architecture.md README.md CONTRIBUTING.md CLAUDE.md deploy/mac-mini`
Expected: PASS, PASS, no output.

- [ ] **Step 5: Commit**

```bash
python scripts/license_headers.py --apply
git add -A docs README.md CONTRIBUTING.md CLAUDE.md deploy server
git commit -m "docs: one model across specs, site, deploy and CLAUDE.md (#418)"
```

- [ ] **Step 6: Open the PR**

Push `feat/single-model-418` and open a PR to `main` titled `feat!: run one model everywhere (#418)` with label `version:minor`, a body that lists the breaking changes (env vars, aliases, report fields, `POST /v1/models/active` with null), `Closes #418` and `Closes #385`, and the rollout steps from Task 14. No AI attribution line.

---

### Task 14: Rollout on the mini (manual, after the PR merges)

**Files:** none in the repo. Hand-patched `~/Library/LaunchAgents/com.doyled-it.sotto.orchestrator.plist` on the mini.

**Interfaces:**
- Consumes: the merged main.
- Produces: the mini, the Mac app and the phone all showing the same model.

- [ ] **Step 1: Record the current state before touching anything**

Run on the mini: `launchctl print gui/$(id -u)/com.doyled-it.sotto.orchestrator | grep -E "SOTTO_MODEL|PREFS|working directory"` and `cat` the prefs file it points at (default `./data/model_prefs.json` relative to the agent's working directory).
Expected: the two tier variables and the current pick (whatever tag the prefs file holds).

- [ ] **Step 2: Update the code**

Run: `git -C ~/projects/sotto pull && cd ~/projects/sotto/server/orchestrator && uv sync`
Expected: clean pull, sync succeeds.

- [ ] **Step 3: Patch the orchestrator plist**

Delete the `SOTTO_MODEL_FAST` and `SOTTO_MODEL_QUALITY` keys. Add `SOTTO_MODEL_PREFS_FILE` = `$SOTTO_HOME/config/model_prefs.json` and copy the existing prefs file there first, so the pick survives. Keep every other hand patch (`OLLAMA_HOST` proxy, `SOTTO_OLLAMA_API_KEY`, `SOTTO_ALLOW_MISSING_PEER`). Do not re-run `install.sh` (it drops the patches).

- [ ] **Step 4: Reload the agent**

Run: `launchctl bootout gui/$(id -u)/com.doyled-it.sotto.orchestrator; launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.doyled-it.sotto.orchestrator.plist` (not `kickstart`, which keeps the old environment).
Expected: the err log has no `ignoring removed model settings` line.

- [ ] **Step 5: Check the server**

Run: `curl -s localhost:8000/v1/models | jq '{active, recommended, evaluations_url, ev: [.models[] | {name, evaluation}]}'` and `curl -s localhost:8000/v1/chat/completions -H 'content-type: application/json' -d '{"model":"sotto","store":false,"messages":[{"role":"user","content":"ping"}]}' | jq .model`
Expected: `active` is the prefs pick, `recommended` matches `comparison.json`, the completion's `model` equals `active`.

- [ ] **Step 6: Rebuild the Mac app**

Run in `mac-app/`: `PATH=$HOME/.rustup/toolchains/stable-aarch64-apple-darwin/bin:$PATH make package`, then open `dist/Sotto.app`, Models pane.
Expected: `Sotto is using <active>`, the recommended row first, `In use` on the active row, verdict lines, the link opens the evaluations page.

- [ ] **Step 7: Reinstall the phone build**

Build and install the debug APK. The reinstall drops the assistant (VIS) binding: re-grant Sotto the assistant role in system settings.
Expected: the badge shows the same tag as the Mac header; the sheet lists the recommended model first with its verdict and the link.

- [ ] **Step 8: Prove they stay in sync**

On the Mac pick another installed model. Bring the phone app to the foreground: the badge changes. Pick back on the phone, send a message from the Mac Chats pane, return to the Models pane: the header follows. Send a phone message: the badge equals the reply's tag.
Expected: the two apps never show different models as in use.
