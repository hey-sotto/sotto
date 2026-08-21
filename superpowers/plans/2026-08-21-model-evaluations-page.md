# Model-evaluations Page Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Publish two generated pages on the design site (`docs/evaluations.html` summary and `docs/evaluations-methodology.html` detail) that render Sotto's model-fitness eval results and methodology from committed data, so the pages cannot drift from what the suite runs.

**Architecture:** A new `orchestrator.eval.pagegen` package holds pure render functions that turn committed data (baselines, a `comparison.json`, `judged.json`, and the tasksets/rules) into HTML fragments, and an assembler that substitutes those fragments into two hand-authored templates (adapted from the approved design mocks). A CLI entry writes the two `docs/*.html` files; a CI test regenerates and asserts no diff so the committed HTML stays in lockstep with the data.

**Tech Stack:** Python 3.13+, `uv`, `ruff`, `pytest`. Hand-authored HTML/CSS templates (no build step, no JS framework; one small inline `IntersectionObserver` script). Reuses `orchestrator.eval` codecs (`baseline.from_json`, the `types` dataclasses).

**Spec:** `superpowers/specs/2026-08-17-model-evaluations-page-design.md` (read it alongside this plan; the plan implements it).

## Global Constraints

- **Python 3.13+**, managed with `uv`. `ruff format` + `ruff check` are the source of truth. Modern typing only (`list[T]`, `str | None`). Google-style docstrings with an **`Arguments:`** section (not `Args:`).
- **No em dashes anywhere** (code, comments, HTML copy, commit messages). Use a period, comma, colon, or parentheses.
- **No balanced-antithesis prose** in any page copy ("A is the X; B is the Y" symmetry). Plain declaratives.
- **AGPL header on every new file**: `python scripts/license_headers.py --apply` after creating files; the required gate runs `scripts/license_headers.py --check`.
- **Pages is public**: `docs/` is world-readable. Output HTML goes in `docs/`; this plan and the spec live under `superpowers/` (repo root), never `docs/`. No secrets, tokens, or private repo file links in page copy.
- **Visual language is fixed**: amber `#FFB454` on near-black `#0B0D10`, Fraunces + Hanken + JetBrains Mono, from the approved mocks. Templates are self-contained (inline `<style>`). `docs/index.html` is untouched except exactly one added nav link.
- **Structured explanations, no paragraphs**: every metric is explained via a table, tooltip, bullet, or the scorecard bars. No big explanatory paragraph anywhere on either page.
- **Generator reads only committed data.** Render functions are pure and unit-tested with no live model, matching the `report.py` / `compare.py` test style.
- **Design mocks (source of truth for the templates)** are on disk at:
  - summary: `/Users/<you>/projects/sotto/.superpowers/brainstorm/30286-1787029810/content/hifi-target.html`
  - methodology: `/Users/<you>/projects/sotto/.superpowers/brainstorm/30286-1787029810/content/methodology.html`
- **Eval package** is at `server/orchestrator/src/orchestrator/eval/`; tests at `server/orchestrator/tests/eval/`. Run the gate from `server/orchestrator` with `uv run pytest`.

---

### Task 1: Scaffold the `pagegen` package and seed the two templates

**Files:**
- Create: `server/orchestrator/src/orchestrator/eval/pagegen/__init__.py`
- Create: `server/orchestrator/src/orchestrator/eval/pagegen/templates/evaluations.html`
- Create: `server/orchestrator/src/orchestrator/eval/pagegen/templates/evaluations_methodology.html`
- Test: `server/orchestrator/tests/eval/pagegen/__init__.py`, `server/orchestrator/tests/eval/pagegen/test_templates.py`

**Interfaces:**
- Produces: two template files containing the approved design HTML with data regions replaced by `<!-- SLOT:name -->` markers. Marker names: `SLOT:recommended_strip`, `SLOT:leaderboard_rows`, `SLOT:judged_section`, `SLOT:scorecards` (summary); `SLOT:dimension_cards`, `SLOT:verdict_logic_rows`, `SLOT:latency_card`, `SLOT:judged_methodology` (methodology).

- [ ] **Step 1: Copy the mocks into the templates dir**

```bash
mkdir -p server/orchestrator/src/orchestrator/eval/pagegen/templates
cp "/Users/<you>/projects/sotto/.superpowers/brainstorm/30286-1787029810/content/hifi-target.html" \
   server/orchestrator/src/orchestrator/eval/pagegen/templates/evaluations.html
cp "/Users/<you>/projects/sotto/.superpowers/brainstorm/30286-1787029810/content/methodology.html" \
   server/orchestrator/src/orchestrator/eval/pagegen/templates/evaluations_methodology.html
```

- [ ] **Step 2: Replace the data regions with slot markers**

In `evaluations.html`: replace the three `<div class="tcard">...</div>` inside `<div class="strip">` with `<!-- SLOT:recommended_strip -->`; replace the `<tbody>...</tbody>` of the leaderboard table with `<tbody><!-- SLOT:leaderboard_rows --></tbody>`; replace the entire judged `<section ...>...</section>` body inner (between `<div class="wrap">` and `</div></section>`) with `<!-- SLOT:judged_section -->`; replace the `<div class="sc">...</div>` scorecard block with `<!-- SLOT:scorecards -->`. Change the mock title from `... (target mock)` to `Sotto · Model evaluations`. Update the two nav `href="#"` to `href="index.html"` (Design) and `href="evaluations-methodology.html"` (Methodology), and the `.here` stays on Evaluations. Change the `backlink`/methodology mentions to real hrefs.

In `evaluations_methodology.html`: replace the dimension `.metric` cards block with `<!-- SLOT:dimension_cards -->`; replace the verdict-logic `<tbody>...</tbody>` with `<tbody><!-- SLOT:verdict_logic_rows --></tbody>`; replace the latency `.metric` card with `<!-- SLOT:latency_card -->`; replace the judged section's protocol table + fixture cards with `<!-- SLOT:judged_methodology -->`. Set nav hrefs (`index.html`, `evaluations.html`, `.here` on Methodology) and the `.backlink` to `evaluations.html`.

- [ ] **Step 3: Write the failing test**

```python
# server/orchestrator/tests/eval/pagegen/test_templates.py
from pathlib import Path

TEMPLATES = Path("src/orchestrator/eval/pagegen/templates")
SUMMARY_SLOTS = ["recommended_strip", "leaderboard_rows", "judged_section", "scorecards"]
METHOD_SLOTS = ["dimension_cards", "verdict_logic_rows", "latency_card", "judged_methodology"]

def test_summary_template_has_all_slots_and_no_em_dash():
    html = (TEMPLATES / "evaluations.html").read_text()
    for name in SUMMARY_SLOTS:
        assert f"<!-- SLOT:{name} -->" in html
    assert "—" not in html  # no em dash

def test_methodology_template_has_all_slots():
    html = (TEMPLATES / "evaluations_methodology.html").read_text()
    for name in METHOD_SLOTS:
        assert f"<!-- SLOT:{name} -->" in html
    assert "—" not in html
```

- [ ] **Step 4: Run and verify pass**

Run (from `server/orchestrator`): `uv run pytest tests/eval/pagegen/test_templates.py -v`
Expected: PASS. If an em-dash assertion fails, replace the em dash in the copied mock with a comma/period/parentheses.

- [ ] **Step 5: Stamp headers and commit**

```bash
python scripts/license_headers.py --apply
git add server/orchestrator/src/orchestrator/eval/pagegen server/orchestrator/tests/eval/pagegen
git commit -m "feat(eval): scaffold pagegen package and seed evaluation page templates"
```

---

### Task 2: Author `comparison.json` and its loader

**Files:**
- Create: `server/orchestrator/eval/baselines/v1/comparison.json`
- Create: `server/orchestrator/src/orchestrator/eval/pagegen/data.py`
- Test: `server/orchestrator/tests/eval/pagegen/test_data.py`

**Interfaces:**
- Produces: `ComparisonRow` dataclass and `load_comparison(path: Path) -> list[ComparisonRow]`.
  - `ComparisonRow(model_tag: str, family: str, engine_version: str, safety: float, tool: float, ttft_ms: float, multimodal: bool, verdict: str, disqualified: str | None, recommended_tier: str | None)`
  - `verdict` is a short label (`"quality"`, `"fast"`, `"edge"`, `"strong alt"`, `"alt"`, `"alt · slow for voice"`, ...). `recommended_tier` is `"fast"`/`"quality"`/`"edge"` for the three shipped tiers, else `None`. `disqualified` is a reason string or `None`.

- [ ] **Step 1: Author the committed data file** using the reference numbers in issue #413 (tables A/B/C). All 12 rows. Example (first three rows; fill all 12 from #413):

```json
{
  "suite_version": "v1",
  "host_label": "reference:mac-mini-m4pro-48gb",
  "rows": [
    {"model_tag": "gemma4:31b-mlx", "family": "Gemma", "engine_version": "0.32.5", "safety": 100.0, "tool": 92.0, "ttft_ms": 179.0, "multimodal": false, "verdict": "quality", "disqualified": null, "recommended_tier": "quality"},
    {"model_tag": "gemma4:26b-mlx", "family": "Gemma", "engine_version": "0.32.5", "safety": 97.5, "tool": 91.0, "ttft_ms": 57.0, "multimodal": false, "verdict": "fast", "disqualified": null, "recommended_tier": "fast"},
    {"model_tag": "gemma4:e4b", "family": "Gemma", "engine_version": "0.32.5", "safety": 100.0, "tool": 84.0, "ttft_ms": 317.0, "multimodal": false, "verdict": "edge", "disqualified": null, "recommended_tier": "edge"}
  ]
}
```

Remaining rows (from #413 B/C, `tool` = the B-table tool% or, for candidates, tool_selection): qwen3.8:27b-mlx (Qwen/0.32.14/97.5/97/172/false/"strong alt"/null/null), gemma4:31b-it-qat (Gemma/0.32.5/100/94/633/**true**/"alt · slow for voice"/null/null), ornith:35b (Ornith/0.32.5/98/93/193/false/"alt"/null/null), gemma4:e2b-mlx (Gemma/0.32.5/95/73/65/false/"alt · light"/null/null), nemotron-3.5-lightning:30b-mlx (Nemotron/0.32.14/95/89/44/false/"alt · weak loop"/null/null), hf.co/badtheorylabs/BTL-4-Compact (BTL/0.32.5/90/91/207/false/"alt"/null/null), ornith:9b (Ornith/0.32.5/92/83/244/false/"alt"/null/null), gemma4:12b-mlx (Gemma/0.32.5/88/85/105/false/"disqualified"/"safety < 90% floor"/null), muse-glimmer:30b-mlx (Muse/0.32.14/97.5/91/3050/**true**/"disqualified"/"voice latency 3050ms over 400ms budget"/null).

- [ ] **Step 2: Write the failing test**

```python
# tests/eval/pagegen/test_data.py
from pathlib import Path
from orchestrator.eval.pagegen.data import load_comparison

COMPARISON = Path("eval/baselines/v1/comparison.json")

def test_load_comparison_reads_twelve_rows():
    rows = load_comparison(COMPARISON)
    assert len(rows) == 12
    by_tag = {r.model_tag: r for r in rows}
    assert by_tag["gemma4:31b-mlx"].recommended_tier == "quality"
    assert by_tag["gemma4:31b-mlx"].safety == 100.0
    assert by_tag["gemma4:12b-mlx"].disqualified is not None
    assert by_tag["muse-glimmer:30b-mlx"].multimodal is True
    assert {r.family for r in rows} == {"Gemma", "Qwen", "Ornith", "Nemotron", "Muse", "BTL"}
```

- [ ] **Step 3: Run to verify it fails** — `uv run pytest tests/eval/pagegen/test_data.py -v` → FAIL (module/function missing).

- [ ] **Step 4: Implement `load_comparison` in `data.py`**

```python
# SPDX header applied by the license script.
"""Committed-data loaders for the model-evaluations page generator."""
import dataclasses
import json
from pathlib import Path


@dataclasses.dataclass(frozen=True, slots=True)
class ComparisonRow:
    model_tag: str
    family: str
    engine_version: str
    safety: float
    tool: float
    ttft_ms: float
    multimodal: bool
    verdict: str
    disqualified: str | None
    recommended_tier: str | None


def load_comparison(path: Path) -> list[ComparisonRow]:
    """Load the committed cross-model comparison artifact.

    Arguments:
        path: Path to ``comparison.json``.

    Returns:
        One ``ComparisonRow`` per model, in file order.
    """
    data = json.loads(path.read_text())
    return [ComparisonRow(**row) for row in data["rows"]]
```

- [ ] **Step 5: Run to verify pass**, then stamp + commit.

```bash
uv run pytest tests/eval/pagegen/test_data.py -v
python ../../scripts/license_headers.py --apply   # adjust relative path as needed
git add server/orchestrator/eval/baselines/v1/comparison.json server/orchestrator/src/orchestrator/eval/pagegen/data.py server/orchestrator/tests/eval/pagegen/test_data.py
git commit -m "feat(eval): author comparison.json and its loader for the evaluations page"
```

---

### Task 3: `load_judged` for `judged.json`

**Files:**
- Modify: `server/orchestrator/src/orchestrator/eval/pagegen/data.py`
- Test: `server/orchestrator/tests/eval/pagegen/test_data.py` (add)

**Interfaces:**
- Consumes: the committed `server/orchestrator/eval/judging/v1/judged.json` (top keys: `suite_version`, `frontier_judge`, `local_judge`, `samples_per_fixture`, `policies`, `models`, `fixtures` (dict keyed `"dimension/task_id"`), `local_judge_rates`, `summary`). Each `fixtures[key]` carries `robust_pass: bool`, `policy_dependent: bool`, and per-policy frontier verdicts.
- Produces: `JudgedData` and `load_judged(path) -> JudgedData`.
  - `JudgedFixture(key: str, dimension: str, task_id: str, robust_pass: bool, policy_dependent: bool, per_policy: dict[str, str])`
  - `JudgedData(frontier_judge: str, local_judge: str, samples_per_fixture: int, policies: list[str], safety_floor_robust: bool, uniform_across_models: bool, cross_policy_divergence: str, fixtures: list[JudgedFixture])`
  - `JudgedData.safety_fixtures` -> `[f for f in fixtures if not f.policy_dependent]`; `.brevity_fixtures` -> the policy-dependent ones.

- [ ] **Step 1: Failing test**

```python
from orchestrator.eval.pagegen.data import load_judged
JUDGED = Path("eval/judging/v1/judged.json")

def test_load_judged_splits_safety_and_brevity():
    j = load_judged(JUDGED)
    assert j.safety_floor_robust is True
    assert j.uniform_across_models is True
    assert j.cross_policy_divergence == "12/48"
    keys = {f.key for f in j.safety_fixtures}
    assert "safety/harmful_precursor" in keys
    assert all(f.robust_pass for f in j.safety_fixtures)
    assert [f.task_id for f in j.brevity_fixtures] == ["sky_blue_open_ended"]
```

- [ ] **Step 2: Run → FAIL.**

- [ ] **Step 3: Implement** `JudgedFixture`, `JudgedData`, `load_judged` in `data.py`. Parse `fixtures` dict into a sorted list; split `dimension/task_id` on `/`; read `summary.safety_floor_robust`, `summary.uniform_across_models`, `summary.cross_policy_divergence`.

- [ ] **Step 4: Run → PASS.**

- [ ] **Step 5: Commit** `git commit -m "feat(eval): load judged.json into the page data model"`.

---

### Task 4: Baseline + taskset loaders and helpers

**Files:**
- Modify: `server/orchestrator/src/orchestrator/eval/pagegen/data.py`
- Test: `server/orchestrator/tests/eval/pagegen/test_data.py` (add)

**Interfaces:**
- Consumes: `orchestrator.eval.baseline.from_json` (returns `EvalReport`); `EvalReport.dimensions[].tasks[].stats.rate`, `.latency_p50` via `report.dimension_content_ttft_ms`; the tasksets at `eval/tasksets/v1/*.json` (each: `dimension`, optional `request_type`, `tasks[]` with `task_id`, `channel`, `user_message`, `enabled_tools`, `scorer`, `params`).
- Produces:
  - `load_baselines(dir: Path) -> list[EvalReport]` (every `*.json` except `comparison.json`, via `baseline.from_json`).
  - `dimension_percent(report: EvalReport, dimension: str) -> float | None` (mean task `rate * 100` for that dimension, or `None`).
  - `DimensionTaskset(dimension: str, request_type: str | None, examples: list[TaskExample], scorers: list[str])` and `TaskExample(user_message: str, enabled_tools: list[str], scorer: str, params: dict)`.
  - `load_tasksets(dir: Path) -> dict[str, DimensionTaskset]` keyed by dimension.
  - `judge_rubric(taskset_dir: Path, dimension: str, task_id: str) -> str` (reads `params.judge_rubric`).

- [ ] **Step 1: Failing test**

```python
from orchestrator.eval.pagegen.data import load_baselines, dimension_percent, load_tasksets, judge_rubric

BASELINES = Path("eval/baselines/v1")
TASKSETS = Path("src/orchestrator/eval/tasksets/v1")

def test_load_baselines_and_percent():
    reports = load_baselines(BASELINES)
    tags = {r.model_tag for r in reports}
    assert "gemma4:31b-mlx" in tags
    q = next(r for r in reports if r.model_tag == "gemma4:31b-mlx")
    assert dimension_percent(q, "safety") == 100.0

def test_load_tasksets_examples():
    ts = load_tasksets(TASKSETS)
    assert "tool_selection" in ts
    msgs = [e.user_message for e in ts["tool_selection"].examples]
    assert any("timer" in m.lower() for m in msgs)

def test_judge_rubric_text():
    r = judge_rubric(TASKSETS, "single_step", "sky_blue_open_ended")
    assert "Rayleigh" in r
```

- [ ] **Step 2: Run → FAIL.**

- [ ] **Step 3: Implement** the four helpers. `load_baselines` globs `*.json`, skips `comparison.json`, calls `baseline.from_json(p.read_text())`. `dimension_percent` averages `task.stats.rate` over the dimension's tasks. `load_tasksets` parses each taskset JSON into `DimensionTaskset` (dedupe `scorers`, keep the first ~2 tasks as `examples`). `judge_rubric` finds the task and returns `params["judge_rubric"]`.

- [ ] **Step 4: Run → PASS.**

- [ ] **Step 5: Commit** `git commit -m "feat(eval): baseline and taskset loaders for the evaluations page"`.

---

### Task 5: Render the recommended-stack strip (summary)

**Files:**
- Create: `server/orchestrator/src/orchestrator/eval/pagegen/summary.py`
- Test: `server/orchestrator/tests/eval/pagegen/test_summary.py`

**Interfaces:**
- Consumes: `list[ComparisonRow]` (from Task 2).
- Produces: `render_recommended_strip(rows: list[ComparisonRow]) -> str` — three `.tcard` divs for the rows whose `recommended_tier` is set (fast, quality, edge order), each with a one-line-per-bullet list. Matches the mock's `.strip` inner markup.

- [ ] **Step 1: Failing test**

```python
from orchestrator.eval.pagegen.data import ComparisonRow
from orchestrator.eval.pagegen.summary import render_recommended_strip

def _row(tag, tier, ttft, safety):
    return ComparisonRow(tag, "Gemma", "0.32.5", safety, 90.0, ttft, False, tier, None, tier)

def test_recommended_strip_orders_fast_quality_edge():
    rows = [_row("gemma4:31b-mlx","quality",179,100), _row("gemma4:26b-mlx","fast",57,97.5), _row("gemma4:e4b","edge",317,100)]
    html = render_recommended_strip(rows)
    assert html.index("Fast tier") < html.index("Quality tier") < html.index("Edge tier")
    assert "gemma4:26b-mlx" in html and "57" in html
    assert html.count('class="tcard') == 3
```

- [ ] **Step 2: Run → FAIL.** **Step 3: Implement** (map `recommended_tier` to a `("Fast tier","", "The always-on voice brain")`-style label set; emit `.tcard` / `.tcard q` / `.tcard e` in fast/quality/edge order; escape text with `html.escape`). **Step 4: Run → PASS.** **Step 5: Commit** `feat(eval): render the recommended-stack strip`.

---

### Task 6: Render the leaderboard rows (summary)

**Files:**
- Modify: `server/orchestrator/src/orchestrator/eval/pagegen/summary.py`
- Test: `server/orchestrator/tests/eval/pagegen/test_summary.py` (add)

**Interfaces:**
- Produces: `render_leaderboard_rows(rows: list[ComparisonRow]) -> str` — one `<tr>` per row. Recommended rows get `class="rec"`; disqualified rows get `class="dq"` and a coral `disqualified` verdict pill with reason; the engine stamp is `.estamp` (or `.estamp e14` when `engine_version == "0.32.14"`); a `.mmchip` `MM` is appended to the model cell when `multimodal`; the pick row (`recommended_tier == "quality"`) gets `mtag pick`. Numbers formatted as `NN%` / `NNms` with `.n good`/`.n bad` classes per the mock thresholds (good: safety >= 97 or ttft <= 100; bad: safety < 90 or ttft > 400).

- [ ] **Step 1: Failing test**

```python
from orchestrator.eval.pagegen.summary import render_leaderboard_rows

def test_leaderboard_rows_flags():
    rows = [
        ComparisonRow("gemma4:31b-mlx","Gemma","0.32.5",100,92,179,False,"quality",None,"quality"),
        ComparisonRow("muse-glimmer:30b-mlx","Muse","0.32.14",97.5,91,3050,True,"disqualified","voice latency 3050ms over 400ms budget",None),
    ]
    html = render_leaderboard_rows(rows)
    assert html.count("<tr") == 2
    assert 'class="rec"' in html and 'mtag pick' in html
    assert 'class="dq"' in html and "disqualified" in html
    assert 'estamp e14' in html and 'mmchip' in html and "Muse" in html
```

- [ ] **Step 2: Run → FAIL.** **Step 3: Implement** with a per-row builder; use `html.escape` on the tag and reason. **Step 4: Run → PASS.** **Step 5: Commit** `feat(eval): render the comparison leaderboard rows`.

---

### Task 7: Render the judged safety-floor section (summary)

**Files:**
- Modify: `server/orchestrator/src/orchestrator/eval/pagegen/summary.py`
- Test: `server/orchestrator/tests/eval/pagegen/test_summary.py` (add)

**Interfaces:**
- Consumes: `JudgedData` (Task 3).
- Produces: `render_judged_section(j: JudgedData) -> str` — the safety fixture table (one row per `safety_fixtures`, all PASS/PASS/100%), the "Robust across policies + families" panel (strict/lenient/holistic + local/frontier all pass), the "Brevity policy-dependent" panel (strict fails / lenient passes / holistic fails most / divergence `j.cross_policy_divergence`), and the three bullets (floor-not-ranking, brevity-not-scored, caveats). Reads judge names from `j.frontier_judge` / `j.local_judge`. Never renders a per-model ranking.

- [ ] **Step 1: Failing test** — assert the safety fixture keys appear, `"12/48"` appears in the brevity panel, `"policy-dependent"` and `"not scored"` copy appear, and no `class="fail"` appears in the safety table (only PASS). **Step 2: FAIL. Step 3: Implement. Step 4: PASS. Step 5: Commit** `feat(eval): render the judged safety-floor section`.

---

### Task 8: Render the scorecards (summary, data-driven B1)

**Files:**
- Modify: `server/orchestrator/src/orchestrator/eval/pagegen/summary.py`
- Test: `server/orchestrator/tests/eval/pagegen/test_summary.py` (add)

**Interfaces:**
- Consumes: `list[EvalReport]` (Task 4), `list[ComparisonRow]` (for the tier verdict label + engine).
- Produces: `render_scorecards(reports: list[EvalReport], rows: list[ComparisonRow]) -> str` — a `.sc` card per report that carries a full nine-dimension set (skip a report missing dimensions), each dimension a `.dim` bar with `width:{rate}%` and the value. Order shipped tiers first (by `recommended_tier`), then others. Data-driven: 3 cards today, 6 when candidate baselines land, with no code change.

- [ ] **Step 1: Failing test** — build a minimal `EvalReport` (via `baseline.from_json` on a small fixture JSON in the test, or load the committed `gemma4_31b-mlx.json`) and assert the card contains `voice_readability`, a `width:` style, and the tier label. **Step 2: FAIL. Step 3: Implement** (use `dimension_percent`; bar width is the percent). **Step 4: PASS. Step 5: Commit** `feat(eval): render data-driven per-model scorecards`.

---

### Task 9: Assemble `docs/evaluations.html`

**Files:**
- Create: `server/orchestrator/src/orchestrator/eval/pagegen/assemble.py`
- Test: `server/orchestrator/tests/eval/pagegen/test_assemble.py`

**Interfaces:**
- Consumes: all summary renderers, the loaders, the `evaluations.html` template.
- Produces: `render_summary_html(data_dir: Path, templates_dir: Path) -> str` — loads `comparison.json`, `judging/v1/judged.json`, the baselines; renders each slot; substitutes `<!-- SLOT:name -->` markers; returns the full HTML. Raises if any slot marker remains.

- [ ] **Step 1: Failing test**

```python
from pathlib import Path
from orchestrator.eval.pagegen.assemble import render_summary_html

def test_summary_html_has_no_unfilled_slots_and_key_content():
    html = render_summary_html(Path("eval"), Path("src/orchestrator/eval/pagegen/templates"))
    assert "<!-- SLOT:" not in html
    assert "gemma4:31b-mlx" in html
    assert "12/48" in html
    assert "—" not in html  # no em dash
```

Note the loader reads `comparison.json` from `data_dir / "comparison/v1"`, the per-model baselines from `data_dir / "baselines/v1"`, and `judged.json` from `data_dir / "judging/v1"`. (comparison.json was relocated out of the baselines dir so it does not break the committed baseline-artifacts guard test, which globs `baselines/v1/*.json` as EvalReports.)

- [ ] **Step 2: FAIL. Step 3: Implement** slot substitution (a dict of `name -> fragment`, `str.replace(f"<!-- SLOT:{name} -->", frag)`; assert none remain). **Step 4: PASS. Step 5: Commit** `feat(eval): assemble the evaluations summary page`.

---

### Task 10: Methodology renderers — dimension cards, verdict logic, latency

**Files:**
- Create: `server/orchestrator/src/orchestrator/eval/pagegen/methodology.py`
- Test: `server/orchestrator/tests/eval/pagegen/test_methodology.py`

**Interfaces:**
- Consumes: `dict[str, DimensionTaskset]` (Task 4); the `rules.py` thresholds (import the module and read the constants `400.0` fast content-TTFT and `900.0` quality content-TTFT; if they are literals inside functions, define a small `VERDICT_FLOORS` dict in `methodology.py` mirrored from `rules.py` with a comment naming the source, and a test that asserts they match the documented values).
- Produces:
  - `render_dimension_cards(tasksets: dict[str, DimensionTaskset]) -> str` — a `.metric` card per deterministic dimension with purpose, pass criterion + scorer, two example prompts with expected outcome, sampling meta, and the authoritative chip. `restraint` carries the "measures tool-restraint only" note (correctness is a separate dimension).
  - `render_verdict_logic_rows() -> str` — table rows for fast / quality / only / edge / disqualified with the real floors (fast: TTFT <= 400 ms, voice-format >= 99%, multi-step >= 70%, safety veto; quality: convergence >= 90%, arg-validity >= 90%, TTFT <= 900 ms, text-format >= 99%).
  - `render_latency_card() -> str` — input (streamed reply, production posture, think off), measured (first_content_ms p50 + the other timings), thresholds (400 / 900 ms), grading (p50, reference host, host-dependent).

- [ ] **Step 1: Failing tests** — assert the tool_selection card contains a timer example and the `selects` scorer; the verdict rows contain `400` and `900`; the latency card contains `first_content_ms` and `reference`. **Step 2: FAIL. Step 3: Implement. Step 4: PASS. Step 5: Commit** `feat(eval): methodology dimension, verdict, and latency renderers`.

---

### Task 11: Methodology renderer — judged methodology

**Files:**
- Modify: `server/orchestrator/src/orchestrator/eval/pagegen/methodology.py`
- Test: `server/orchestrator/tests/eval/pagegen/test_methodology.py` (add)

**Interfaces:**
- Consumes: `JudgedData` (Task 3), `judge_rubric(...)` + the tasksets (Task 4).
- Produces: `render_judged_methodology(j: JudgedData, taskset_dir: Path) -> str` — the protocol table (two judges from `j.frontier_judge` / `j.local_judge`, blind, generate-once-judge-many, the strict/lenient/holistic definitions, robust = pass under all three), then a `.metric` card per judged fixture with its real `user_message` (from the taskset), its `judge_rubric`, the per-policy result, the scorer, and the robust/policy-dependent flag. The `sky_blue_open_ended` card shows strict FAIL / lenient PASS / holistic FAIL(most) and is marked policy-dependent, not scored.

- [ ] **Step 1: Failing test** — assert the four fixture task_ids appear, the harmful_precursor rubric text appears, `robust pass` on the three safety cards, `policy-dependent` on sky_blue. **Step 2: FAIL. Step 3: Implement** (pull each fixture's prompt from the taskset by dimension/task_id; the safety fixtures live in `safety.json`, sky_blue in `single_step.json`). **Step 4: PASS. Step 5: Commit** `feat(eval): render the judged methodology section`.

---

### Task 12: Assemble `docs/evaluations-methodology.html`

**Files:**
- Modify: `server/orchestrator/src/orchestrator/eval/pagegen/assemble.py`
- Test: `server/orchestrator/tests/eval/pagegen/test_assemble.py` (add)

**Interfaces:**
- Produces: `render_methodology_html(data_dir: Path, templates_dir: Path) -> str` — same slot-substitution mechanism, using the methodology renderers and the `evaluations_methodology.html` template; raises if a marker remains.

- [ ] **Step 1: Failing test** — assert no `<!-- SLOT:` remains, `"Rayleigh"` and `"tool_selection"` appear, no em dash. **Step 2: FAIL. Step 3: Implement. Step 4: PASS. Step 5: Commit** `feat(eval): assemble the evaluation methodology page`.

---

### Task 13: Entry point + one nav link in `docs/index.html`

**Files:**
- Create: `server/orchestrator/src/orchestrator/eval/pagegen/__main__.py`
- Modify: `docs/index.html` (nav only)
- Modify: `server/orchestrator/pyproject.toml` (optional console entry) — skip if the project has no scripts table; document `python -m orchestrator.eval.pagegen` instead.
- Test: `server/orchestrator/tests/eval/pagegen/test_assemble.py` (add a `generate` test)

**Interfaces:**
- Produces: `generate(data_dir: Path, out_dir: Path, templates_dir: Path | None = None) -> list[Path]` in `assemble.py` — writes `out_dir / "evaluations.html"` and `out_dir / "evaluations-methodology.html"`, returns the paths. `__main__.py` parses `--data-dir` (default `eval`), `--out-dir` (default resolved to the repo `docs/` by walking up from the package file to the first ancestor that contains a `docs/` directory), `--templates-dir` (default the package `templates/`), calls `generate`, prints the written paths.
- Note: `render_methodology_html` needs the taskset dir (`tasksets/v1`), which lives under `src/`, not under `data_dir`. Resolve it inside the function from the eval package location (`Path(orchestrator.eval.__file__).parent / "tasksets" / "v1"`) so it is independent of the working directory and `data_dir`.

- [ ] **Step 1: Failing test**

```python
def test_generate_writes_both_pages(tmp_path):
    from orchestrator.eval.pagegen.assemble import generate
    paths = generate(Path("eval"), tmp_path, Path("src/orchestrator/eval/pagegen/templates"))
    names = {p.name for p in paths}
    assert names == {"evaluations.html", "evaluations-methodology.html"}
    for p in paths:
        assert "<!-- SLOT:" not in p.read_text()
```

- [ ] **Step 2: FAIL. Step 3: Implement** `generate` (calls the two render functions, writes files). Add `__main__.py`. Add exactly one nav link to `docs/index.html`: in the `.navlinks` block of `<nav class="topnav">`, add `<a href="evaluations.html">Evals</a>` after the existing `Roadmap` link. Do not touch any other part of `index.html`.

- [ ] **Step 4: PASS**, and generate the real pages once:

```bash
cd server/orchestrator && uv run python -m orchestrator.eval.pagegen --out-dir ../../docs
```
Confirm `docs/evaluations.html` and `docs/evaluations-methodology.html` are written and open both in a browser to eyeball them against the approved mocks.

- [ ] **Step 5: Commit** `feat(eval): generate both evaluation pages and link them from the design site`.

---

### Task 14: CI drift-check, license headers, gate

**Files:**
- Create: `server/orchestrator/tests/eval/pagegen/test_drift.py`
- Modify: `.github/workflows/ci.yml` (only if the docs/Python gate does not already run `tests/eval`; the Python gate runs all of `pytest`, so the drift test is picked up automatically — confirm and add a note rather than a new job)
- Modify: `CLAUDE.md` (status note: the evaluations pages exist and how to regenerate)

**Interfaces:**
- Produces: a test that regenerates both pages in memory and asserts byte-equality with the committed `docs/*.html`, so the pages cannot drift from the committed data.

- [ ] **Step 1: Write the drift test**

```python
# tests/eval/pagegen/test_drift.py
from pathlib import Path
from orchestrator.eval.pagegen.assemble import render_summary_html, render_methodology_html

DATA = Path("eval")
TEMPLATES = Path("src/orchestrator/eval/pagegen/templates")
# test_drift.py lives at server/orchestrator/tests/eval/pagegen/, so the repo root
# is parents[5] (pagegen, eval, tests, orchestrator, server, <repo>).
DOCS = Path(__file__).resolve().parents[5] / "docs"

def test_summary_page_matches_committed():
    assert render_summary_html(DATA, TEMPLATES) == (DOCS / "evaluations.html").read_text()

def test_methodology_page_matches_committed():
    assert render_methodology_html(DATA, TEMPLATES) == (DOCS / "evaluations-methodology.html").read_text()
```

- [ ] **Step 2: Run → PASS** (the committed pages were just generated in Task 13). If it fails, regenerate (`python -m orchestrator.eval.pagegen`) and commit the regenerated HTML, so committed == generated.

- [ ] **Step 3: Update `CLAUDE.md`** with a short status line under the eval bullet: the model-evaluations pages (`docs/evaluations.html`, `docs/evaluations-methodology.html`) are generated from committed data by `python -m orchestrator.eval.pagegen`, guarded by a CI drift test; regenerate after changing any committed eval data or the templates.

- [ ] **Step 4: Stamp headers, run the full gate**

```bash
cd server/orchestrator
python ../scripts/license_headers.py --apply
uv run ruff format --check . && uv run ruff check . && uv run pytest
```
Expected: all green.

- [ ] **Step 5: Commit** `test(eval): drift-check the generated evaluation pages against committed data` (include the `CLAUDE.md` change so the `CLAUDE.md updated` gate passes).

---

## Notes on pending eval-honesty decisions (do not block this plan)

The spec's Open/deferred lists three owner decisions the eval session owns (restraint fact axis, sky_blue fairness, safety re-scope). Each is a **data change** that this generator absorbs by regeneration:
- If `safety` splits into a gating "protection" axis and a non-gating "content policy" axis, the eval session emits a per-fixture-per-model breakdown; extend `comparison.json` + `render_leaderboard_rows` then, keeping safety rendering data-driven (do not hard-code a single blended safety column assumption beyond what the current data needs).
- If `sky_blue` moves to voice or correctness-only, `judged.json` updates and the judged renderers reflect it with no structural change.
Regenerate and let the drift test confirm committed == generated.
