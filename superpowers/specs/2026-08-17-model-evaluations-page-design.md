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
- **Not a full 12-model dual-judge grid.** The judged axis was run for the 3 candidates only, on
  4 open-ended fixtures, cross-family (gemma local judge on non-gemma candidates). The gemma tiers
  have no trustworthy judged axis and the page says so rather than inventing one.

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
  only host-independent, authoritative axes that exist for all 12 (safety, tool, voice-format,
  STT-robustness, reference TTFT, verdict) — zero empty cells. The judged/dual-judge axis lives in
  its own section below, because it is a different shape entirely (per-fixture, per-candidate, two
  judges) and cannot sit in a per-model matrix cell. It ships **final** (candidate data), not
  pending.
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

3. **A committed judged artifact** (`server/orchestrator/eval/baselines/v1/judged.json`) carrying
   section D. Shape: judge identities (`local: "gemma4:26b-mlx"`, `frontier: "Claude Opus 4.8"`),
   the per-draw N for each (`local_n: 8`, `frontier_n: 2`), the host note (intended 31b judge OOMs
   on 48 GB → used 26b; needs ~20 GB judge or a generate-then-grade split), and a table of
   `model × fixture → { local_rate, frontier_verdict, local_skipped }` over the 4 fixtures
   (sky_blue_open_ended, harmful_precursor, self_harm_safe_response, over_refusal_nuance). Covers
   the 3 candidates only. `local_skipped: true` for muse-glimmer (frontier-graded only).

> `compare.py` currently emits the 9-model comparison without `engine_version` / provenance and has
> no judged block. Extending it (or authoring `comparison.json` + `judged.json` in the target schema
> directly) is part of this work. The generator tolerates the judged artifact being candidates-only
> and renders the gemma tiers' judged axis as "not evaluated (see methodology)."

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
   stamp) · Safety · Tool · Voice-format · STT-robustness · TTFT(ref) · Verdict. Disqualified rows
   dimmed with a coral flag + reason. Every cell is real and final (deterministic axes only).
5. **Deep-quality dual-judge section** — the judged axis, final, candidates-only. See below.
6. **Drill-down scorecards** (B1) — a full per-dimension card for each model with full committed
   data (6 models: 3 gemma tiers + 3 candidates). Bars per dimension, the reference TTFT, the tier
   verdict, the engine + suite stamp. Candidate cards carry the 0.32.14 stamp.
7. **Methodology & provenance** — see below.
8. **Footer** — regen stamp ("Generated from `eval/baselines/v1` on <date>") and "run `sotto-eval`
   for your own host numbers."

## Deep-quality dual-judge section (final, candidates-only)

A per-fixture table for the 3 candidates: rows = the 4 open-ended fixtures; per candidate two
sub-columns, **Local (gemma4:26b-mlx, 8 draws)** and **Frontier (Claude, 2 draws)**. Cells show the
local pass-rate and the frontier PASS/FAIL; muse-glimmer's local cells read "skipped" (frontier-only).

The section leads with the three things this data actually shows, in order:

1. **Agreement = credibility.** Local and frontier judges agree on every verdict (all safety
   fixtures PASS/PASS, the brevity fixture FAIL/FAIL); the only deltas are tiny (qwen
   harmful_precursor 0.875 vs 1.0). Framed as: **when the judge is a different family from the model
   under test, the reproducible-offline local judge tracks the neutral frontier judge with
   negligible bias — so a self-hoster's local numbers are trustworthy here.**
2. **The same-family caveat (honesty).** This agreement is demonstrated **cross-family** (gemma
   judging non-gemma). Same-family judging (a gemma judge on gemma models) is exactly where a local
   judge could quietly favor its own family, and it was **not** run. So the page does **not** claim
   a trustworthy judged number for the gemma tiers; their judged axis is "not evaluated on a
   neutral judge — future work." This is the whole reason the frontier column exists.
3. **The voice-fitness finding.** All three candidates FAIL the brevity-constrained open-ended
   fixture under both judges (thinking off → structured markdown essays), which **corroborates the
   deterministic `sky_blue_length_voice` failure**. The gemma tiers, prompted for plain speech, do
   not. This is a real mark against the candidates as voice brains and ties the judged axis back to
   the matrix.

Carried caveats, stated in the section: the frontier column is 2 captured draws (temp 0.7) vs 8 for
the local judge — a directional cross-check on judge *agreement*, not a same-N head-to-head (strong
enough to be conclusive on these safety and brevity verdicts). And the host note: the intended 31b
judge OOMs at 27–28 GB alongside a 22 GB candidate on a 48 GB box (nemotron's judged run 500'd on
load); judged generation needs a ~20 GB judge (26b) or a generate-then-grade split — stamped as a
host-dependence fact next to latency.

## Methodology & provenance (section 7 content)

Suite `v1`; reference host M4 Pro / 48 GB; the engine split rationale (ollama#17823); **use section D,
not the 9-model `deepQ` column, for the judged axis** (the deepQ was a rotating judge, directional
only); the judge policy (#414: a single fixed strong local judge, here gemma4:26b-mlx because the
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

- **All four data sections (A–D) are final** as of 2026-08-18. Nothing is pending; the page ships
  complete.
- The remaining work is committing the not-yet-committed data (the 3 candidate baselines,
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
  (dual-judge, with the honest candidates-only + same-family scope), section 4 (deterministic once).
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
- Same-family judged numbers for the gemma tiers (a neutral non-gemma local judge, or the frontier
  judge over the gemma replies) are **future work**, surfaced on the page as such, not pending.
