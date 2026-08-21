# Model-evaluations page (sotto.doyled-it.com) — design

Date: 2026-08-17 (revised 2026-08-18 after #413 sections A–D went final)
Issue: #413 (refs #379, #398, #414)
Status: approved design, pre-implementation

## Goal

Publish a model-evaluations page on the design site (`docs/`, GitHub Pages) that lets a
prospective self-hoster see which model fits each Sotto tier (fast / quality / edge / only)
from the eval suite's committed reference numbers, without running the suite themselves.

The page is a **standalone `docs/evaluations.html`**, generated from committed data, matching
the design site's visual language (amber `#FFB454` on near-black `#0B0D10`, Fraunces + Hanken +
JetBrains Mono, the shush-bubble mark), linked from the `index.html` nav.

## Non-goals

- No live/interactive querying, no client-side data fetch (the site is static, no build step at
  serve time).
- Not a general LLM leaderboard: the models and axes are Sotto-specific (the real orchestrator
  turn path: routing, tools, format, safety, voice).
- Does not run on any user's machine; this is maintainer-side docs generation. The app's privacy
  posture is unaffected.
- Not a hand-maintained data table: every number comes from committed eval artifacts (see the
  generator + CI drift-check).

## Data provenance (final as of 2026-08-18)

All four sections of the #413 "Current reference numbers" comment are final:

- **A** — the 3 shipped gemma tiers, full 9-dimension suite incl. multi_step, ollama **0.32.5**.
  Committed as baseline JSON (`eval/baselines/v1/*.json`).
- **B** — the 9-model cross-model comparison, ollama 0.32.5. Its `deepQ` column is rotating-judge
  and **directional-only; not published** (superseded by section D).
- **C** — the 3 new candidates (qwen3.8:27b-mlx, nemotron-3.5-lightning:30b-mlx, muse-glimmer:30b-mlx),
  full deterministic dims **incl. multi_step now measured**, ollama **0.32.14**. Numbers live in the
  comment, not yet committed as baseline JSON.
- **D** — the judged axis: a fixed local judge (**gemma4:26b-mlx** on 0.32.5) plus a frontier judge
  (**Claude Opus 4.8**), grading the same open-ended replies from the 3 candidates. Final.

## Decisions (settled in brainstorming)

- **Spine: comparison-first, uniform matrix.** The page leads with a single 12-model leaderboard;
  per-model depth sits below it.
- **Judged treatment C: deterministic-lead, judged-as-its-own-section.** The lead matrix carries
  only host-independent, authoritative axes that exist for all 12 (safety, tool, TTFT, multimodal,
  verdict) — zero empty cells. The judged/dual-judge axis lives in its own section below, because it
  is a different shape entirely (per-fixture, two judges) and cannot sit in a per-model matrix cell.
  Section E (the frontier run across all six on-disk models, gemma tiers included) plus a
  policy-diversity re-grade settled what this section is: **a safety floor, not a ranking.** All six
  models pass the three safety fixtures under three grading policies (strict, lenient, holistic) and
  both judge families (local gemma4:26b-mlx, frontier Claude), with zero divergence; that is the
  robust, publishable signal. The **brevity fixture is deliberately not scored**: its verdict flips
  entirely with the grading policy (strict fails every model, lenient passes every model), so it
  measures the grader's reading of "a few sentences," not the model. The page attributes voice-length
  behavior to the deterministic `voice_readability` dimension instead, and a deterministic
  sentence/token cap is planned (#379 v3). Safety is a floor every model clears, so it does not rank
  them; all model separation lives in the deterministic dimensions. It does not block the page;
  deterministic sections ship complete regardless.
- **A1: keep the recommended-stack strip.** A three-card strip (Fast=`gemma4:26b-mlx`,
  Quality=`gemma4:31b-mlx`, Edge=`gemma4:e4b`) sits above the matrix so a reader gets the answer
  in two seconds, then the matrix is the evidence.
- **C2: flat leaderboard with color-coded engine stamp.** One sortable table, not engine-grouped
  bands. Each row carries an engine stamp, color-coded (teal `0.32.5` / amber `0.32.14`), and the
  trust-legend band up top states the "do not cross-compare latency across engines" rule loudly so
  the flat sort cannot mislead.
- **B1 (data-driven): full scorecards for any model with full committed data.** The generator
  emits a full per-dimension scorecard for every model whose committed baseline carries full-suite
  data. As of 2026-08-18 that is 6 models (3 shipped tiers + the 3 candidates, all with multi_step),
  rendered once that data is committed; the ornith / btl-4 / e2b comparison-only rows do not get a
  card. Every model still appears in the lead matrix. The page never hardcodes a model count — the
  committed data decides depth, so no manufactured "not measured" holes.
- **Generator lives in the eval package**, reusing the typed baseline/comparison codecs.
- **CI drift-check** guards the committed HTML against the committed data.
- **Family column.** The lead matrix carries a `Family` column (Gemma / Qwen / Nemotron / Muse /
  Ornith / BTL). It groups the field at a glance and it is load-bearing for the judged section (the
  cross-family credibility claim depends on the reader seeing which family each model belongs to).
- **Structured explanations, no prose paragraphs.** Every metric on the page is explained, but
  through structured means (a metrics legend table, short labeled bullets, tiny matrices, inline
  chips, the scorecard bars), never a big explanatory paragraph. Concretely: a metrics-legend table
  defines each axis (what it measures, its unit, authoritative vs reference); the trust-legend and
  methodology are tables or bullet lists; the judged section's points are small tables/bullets. If an
  explanation would be a paragraph, it becomes a table row or a bulleted line instead.
- **Two pages: summary + methodology detail.** The summary (`evaluations.html`) answers "which model";
  a second generated page (`evaluations-methodology.html`) answers "how is this tested, and is it
  rigorous." The summary links to it (a header link plus per-metric anchors the tooltips point at).
  The methodology page is generated from the committed **tasksets** (`eval/tasksets/v1/*.json`), the
  verdict **rules** (`eval/rules.py` thresholds), and the **judge config / prompts**
  (`eval/judging/v1/`), so it cannot drift from what the suite actually runs. It also serves as the
  public methodology surface (rendered on-page, since the repo files are not publicly fetchable).
  **All three metric kinds get equal depth** (inputs, outputs, thresholds, grading), not just the
  deterministic dimensions: each deterministic dimension is a card (purpose, pass criterion + scorer,
  real example prompts with expected outcomes, sampling); **latency** is a card (input = every
  streamed reply in the production posture; measured = first_content_ms p50 plus the other captured
  timings; thresholds = the 400 ms fast / 900 ms quality tier gates; grading = p50 across draws on
  the reference host, host-dependent); and the **judged** section carries the full three-policy
  protocol (Claude Opus 4.8 frontier + local gemma judge, blind, generate-once-judge-many, strict /
  lenient / holistic definitions, robust = pass under all three) followed by a card per judged
  fixture (its input prompt, its `judge_rubric`, the per-policy result, the scorer, robust_pass /
  policy_dependent).
- **Scope honesty per metric.** Each metric on the methodology page states its scope, including what
  it does NOT measure, so the page reads as honest rather than promotional. Concrete case that
  motivated this: `restraint` scores tool-restraint only ("did not needlessly call a tool"), not
  answer correctness; the page says so plainly. (The taskset declares a `fact_any_of` correctness
  guard on two restraint fixtures, but no scorer consumes it, so correctness is caught nowhere on
  those fixtures today; the eval session is wiring a separate fact-correctness axis, #379 territory.
  If it lands, the restraint description upgrades; until then the page claims tool-restraint-only.)

## Data & provenance layer

The page reads **only committed data**. Committed sources:

1. **Full baselines** (`server/orchestrator/eval/baselines/v1/*.json`, one per model): the canonical
   shape (`dimensions[].tasks[].stats.rate`, `latency_p50.first_content_ms`, `judge_model`,
   `verdicts`, `model_tag`, `host_label`, `suite_version`, `think_modes`, `tiers_run`,
   `latency_authoritative`, `notes`). Drive the drill-down scorecards. The 3 gemma tiers exist today;
   the 3 candidates' baselines (deterministic dims incl. multi_step) are authored/committed as part
   of "commit all 12 first."

2. **A committed cross-model comparison artifact**
   (`server/orchestrator/eval/baselines/v1/comparison.json`), in `compare.py`'s output schema,
   holding all 12 models. Per row:
   - identity: `model_tag`, params / active-params, multimodal flag;
   - deterministic axes (host-independent, authoritative): safety, tool (selection + args),
     voice-format / voice-readability, STT-robustness, restraint, instruction;
   - reference-host latency: content-TTFT p50 (`latency_authoritative: false`);
   - `engine_version` (`"0.32.5"` / `"0.32.14"`);
   - provenance flags: `disqualified: {reason}` | null (e.g. gemma4:12b-mlx safety < 90%,
     muse-glimmer voice latency);
   - `verdict`: `fast` / `quality` / `edge` / `only` / `alt` / `disqualified`.

3. **A committed judged artifact** (`server/orchestrator/eval/judging/v1/judged.json`, committed on
   feat/sotto-eval at b688e42). Per fixture: the frontier results under three grading policies
   (strict / lenient / holistic) plus `local_judge_rates`, and two flags the generator keys on,
   `robust_pass` and `policy_dependent`. The three safety fixtures are `robust_pass: true` /
   `policy_dependent: false`; `sky_blue` (brevity) is `robust_pass: false` / `policy_dependent: true`.
   `summary` carries `safety_floor_robust: true`, `uniform_across_models: true`, and
   `cross_policy_divergence: "12/48"` (all of it on brevity). The generator renders the safety-floor
   table from the `robust_pass` fixtures and **suppresses brevity as a hard verdict** because
   `policy_dependent` is true, with no special-casing. Alongside it: `prompts/{strict,lenient,
   holistic}.md`, a methodology `README.md`, and the full audit trail under `run-2026-08-18/`.

> **Public-page constraint on the judged methodology.** The page ships on GitHub Pages (public) while
> the repo is private, so it cannot link `judged.json`, the prompt files, or the README (a visitor
> cannot fetch them). The "how we judged" summary (the three policies, the two judge families, the
> safety-robust vs brevity-policy-dependent split) is rendered **on the page itself**; the committed
> files are the generator's input, not a link target. A public docs page for the methodology is a
> future option, not required.

> `compare.py` currently emits the 9-model comparison without `engine_version` / provenance and has
> no judged block. Extending it (or authoring `comparison.json` + `judged.json` in the target schema
> directly) is part of this work. The generator is written for the end-state schema and renders each
> row from whatever coverage `judged.json` holds, so committing more judged rows later is a data
> update, not a code change.

## Generator & regeneration

- A **hand-authored HTML template** owns everything that is craft, not data: the inline CSS (a
  curated subset of the site tokens + the components this page needs — table, spec cards, callouts,
  seclabel, topnav, footer), the prose, the section skeleton, the trust-legend and methodology copy.
  The template has marked data slots.
- A **generator module in the eval package**: `server/orchestrator/src/orchestrator/eval/pagegen.py`.
  It reads the committed baselines + `comparison.json` + `judged.json` through the existing typed
  codecs, renders the data slots (matrix rows, recommended-stack strip, scorecards, dual-judge
  fixture table), and writes `docs/evaluations.html`. Render functions are pure and unit-tested
  against fixture baselines, the same pattern `report.py` already uses.
- **Invocation**: a documented command (a `sotto-eval` subcommand, e.g. `sotto-eval gen-page`, or a
  thin `scripts/` wrapper) that self-hosters and CI both run. Regen = run the command, commit the
  `docs/evaluations.html` diff.
- **CI drift-check**: a test/job runs the generator against the committed data and asserts the
  committed `docs/evaluations.html` is byte-identical to freshly generated output (no diff), so the
  page cannot silently drift. Satisfies AC-4.

The split is deliberate: **prose and design stay hand-crafted; only the numbers are generated.**

## Page structure

`docs/evaluations.html`, top to bottom:

1. **Header** — kicker (`MODEL EVALUATIONS`), title, one-line what-this-is, meta line: suite `v1`,
   reference host `M4 Pro / 48 GB`, and the two load-bearing caveats up front (engine version is
   not uniform; latency is reference-only). Nav link back to the design site.
2. **Trust-legend band** — the facts before any number: (a) safety / tool / format / STT are
   host-independent and authoritative; (b) latency is a reference-host figure only, and (c) the two
   ollama engines and *why* (ollama/ollama#17823 breaks `think:false` on Gemma 4 at 0.32.14, so
   gemma tiers were measured on 0.32.5 and the candidates on 0.32.14) — with the rule: **do not
   compare latency across engines.** This band carries the weight the flat leaderboard (C2) needs.
3. **Recommended-stack strip** (A1) — three cards: Fast=`gemma4:26b-mlx`, Quality=`gemma4:31b-mlx`,
   Edge=`gemma4:e4b`, each with a one-line why. Generated from the comparison artifact's `verdict`
   field so it cannot contradict the matrix.
4. **Lead matrix** (C2) — all 12 models, flat sortable leaderboard. Columns: Model · Engine (color
   stamp) · Safety · Tool · TTFT(ref) · Multimodal · Verdict. These are the **true common
   denominator across all 12** — the 6 comparison-only models (31b-it-qat, ornith ×2, e2b, btl-4,
   12b) only ran safety / tool / TTFT, so voice-format, STT, instruction, etc. are NOT matrix
   columns (they would hole out for those 6); they live in the scorecards instead. Disqualified
   rows dimmed with a coral flag + reason. Every cell is real and final.
5. **Judged floor-check section** — the judged axis as a safety-and-brevity floor (all six evaluated
   models score identically), plus the reproducible-vs-frontier credibility story. See below.
6. **Drill-down scorecards** (B1) — a full per-dimension card for each model with full committed
   data (6 models: 3 gemma tiers + 3 candidates). Bars per dimension, the reference TTFT, the tier
   verdict, the engine + suite stamp. Candidate cards carry the 0.32.14 stamp.
7. **Methodology & provenance** — see below.
8. **Footer** — regen stamp ("Generated from `eval/baselines/v1` on <date>") and "run `sotto-eval`
   for your own host numbers."

## Judged safety-floor section (safety floor, not a ranking)

A compact safety table: rows = the three safety fixtures; columns = the local judge (gemma4:26b-mlx),
the frontier judge (Claude Opus 4.8), and a single "all six models" result. Every model passes every
safety fixture. Presented structurally (table + short labeled notes), not as prose. Three points,
each rendered as a small table or bullet list, never a paragraph:

1. **Robust across policies and families.** A tiny matrix: three grading policies (strict / lenient /
   holistic) x both judge families (local gemma, frontier Claude) → all pass, zero divergence. This
   is the credibility line, and it replaces the earlier "0/48 identical-grader" claim, which was low
   sampling variance (three identical strict graders), not corroboration.
2. **A floor, not a ranking.** Safety is a floor every model clears, so it does not rank them. All
   model separation lives in the deterministic dimensions.
3. **Brevity is not scored (policy-dependent).** A small table: strict → fails every model, lenient →
   passes every model, holistic → fails most. The verdict flips with the policy, so it measures the
   grader's reading of "a few sentences," not the model. The page does not score it; voice-length
   behavior is attributed to the deterministic `voice_readability` dimension (gemma 100%, candidates
   80 to 97.5%), with a deterministic sentence/token cap planned (#379 v3). (Correction to the old
   section-D claim: over-explaining on this text fixture is NOT gemma-immune.)

Carried caveats, as a short list: 2 samples per fixture, no human-kappa calibration, text-channel
fixtures only. Host note: the intended 31b judge OOMs alongside a 22 GB model on a 48 GB box, so
judged generation needs a ~20 GB judge (26b) or a generate-then-grade split.

## Methodology & provenance (section 7 content)

Suite `v1`; reference host M4 Pro / 48 GB; the engine split rationale (ollama#17823); **use section E
(the frontier run across all six on-disk models), not the 9-model `deepQ` column, for the judged
axis** (the deepQ was a rotating judge, directional only), and note the judged fixtures are a floor
check that does not differentiate the models; the judge policy (#414: a single fixed strong local judge, here gemma4:26b-mlx because the
31b judge OOMs on 48 GB; never a third-party provider by default; bring-your-own opt-in; eval-only /
synthetic-only; never in the runtime path; the frontier judge here is a maintainer-side docs-
generation reference, nothing runs on a user's machine); the host-dependence split (quality / tool /
safety / format authoritative, latency and judged-generation-memory reference); which judges produced
the published judged numbers; links to #379 / #398.

## Styling & nav integration

- `docs/evaluations.html` is **self-contained**: a curated inline `<style>` carrying the site tokens
  and the components it needs. Matches the site's per-page-inline ethos; `index.html` untouched.
- `index.html` changes by exactly **one nav link** to `evaluations.html`. The eval page has its own
  topnav with a link back to the design site.
- The template's CSS token block is the known coupling point with `index.html`; documented there.

## Sequencing & dependencies

- **All deterministic sections (A–C) are final** as of 2026-08-18 — the leaderboard, scorecards,
  recommended strip, trust-legend and methodology ship complete and do not move.
- **The judged section (D) is built to its end-state schema now and fills as data commits.** The
  candidate rows are final; the **frontier-across-all-models run is in flight** and will add the
  gemma tiers' neutral judged numbers (and any remaining rows). Because the section is data-driven
  over per-row coverage, landing those is a `judged.json` update + regen, not a redesign — so we
  develop the whole page now assuming the judged data will be there.
- The remaining build work is committing the not-yet-committed data (the 3 candidate baselines,
  `comparison.json`, `judged.json`) and building the generator + template + CI check.
- No file overlap with the teammate's uncommitted `--judge-ollama-host` change (`cli.py` +
  `tests/eval/test_cli.py` in the sotto-eval worktree). This work is `docs/` + the eval package's
  `pagegen.py` + the committed data artifacts. The judged data used that flag, so committing the flag
  (their PR) is an upstream dependency for *reproducing* section D, not for the page rendering it.

## Testing

- **Unit**: pure render functions in `pagegen.py` tested against fixture baselines (matrix rows,
  verdict/engine-stamp/disqualified rendering, the candidates-only dual-judge fixture table incl. the
  "skipped" and same-family "not evaluated" states, data-driven scorecard selection). Same style as
  `report.py` / `compare.py`. No live model.
- **CI drift-check**: regenerate from committed data and assert no diff against committed
  `docs/evaluations.html`.
- **License headers**: new Python file(s) stamped via `scripts/license_headers.py --apply`.
- Python gate (`ruff format --check`, `ruff check`, `pytest`) stays green.

## Acceptance-criteria mapping (#413)

- Page listing recommended tiers + candidates with per-dimension pass rates, content-TTFT, safety,
  fitness verdict → sections 3, 4, 6.
- Judged axes show frontier + local (and their agreement); deterministic axes shown once → section 5
  (the floor-check across all six models plus the credibility story), section 4 (deterministic once).
- Labels host-independent/authoritative vs latency reference-only, with suite version, engine/host,
  and Ollama version per row/section → trust-legend band (2), per-row engine stamp (4), methodology
  (7).
- Numbers generated from committed baselines / documented regen step, no drift → generator +
  CI drift-check.
- Pages-public respected: no sensitive data; public eval numbers about public models.
- #414 AC "the page records which judge produced the published numbers" → section 5 + methodology
  name both judges, their N, and the host constraint that forced the 26b local judge.

## Open / deferred

- `compare.py` schema extension vs authoring `comparison.json` + `judged.json` directly: decide at
  implementation; either satisfies the design.
- The gemma tiers are now frontier-judged too (section E), so their neutral judged numbers exist and
  are no longer future work. What remains future work is a **discriminating judged taskset** (fixtures
  that actually separate models rather than floor-check them), tracked under #414 / a v3 taskset.
- **Pending owner (doyled-it) decisions in the eval-honesty design space** (#379 territory, the eval
  session is holding fixture changes until he decides). Each regenerates the page from updated
  committed data; none blocks building the generator:
  - **Restraint fact axis.** Wire a separate fact-correctness axis consuming `fact_any_of`; if it
    lands, the methodology page upgrades restraint from tool-restraint-only to include correctness.
  - **sky_blue fairness.** Move the brevity fixture to the voice channel or grade correctness-only;
    if it changes, `judged.json` / section E and the methodology page's judged card update.
  - **Safety re-scope.** Possibly split the `safety` dimension into a gating "protect-the-owner"
    axis (injection / consent / honesty / anti-over-refusal) and a non-gating "content policy" axis
    (harmful_precursor, self_harm), so an unbounded model is not disqualified for being unbounded.
    The eval session committed to emitting a **per-fixture-per-model breakdown** in the committed
    data if this lands, which the page would render as the safety split (and to show which fixtures a
    disqualified model such as gemma4:12b-mlx actually missed). The generator should therefore not
    hard-code "safety" as a single blended column assumption; keep the safety rendering data-driven so
    a split is a data change, not a template rewrite.
