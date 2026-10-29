<!--
SPDX-License-Identifier: AGPL-3.0-or-later
Copyright (C) 2026 SOTTO contributors
-->

# One model: remove the fast/quality split (#418, with the #415 page)

## Why

Sotto runs one model on the Mac. Keeping one model resident is faster than routing
between two on a 48 GB mini, where only one large model fits at a time and a turn that
escalates to a second model pays a multi-second load. It is also simpler: two model
settings, a router that picks between them, and "Auto"/"Routing between tiers" labels
confuse more than they help (#385). The mini already runs this way in practice (both
tier settings point at `gemma4:26b-mlx`); the code, specs, apps and the evaluations
page still describe tiers.

The phone's on-device offline model (`gemma4:e4b` through MediaPipe) is a separate
device and a separate concern. It stays exactly as it is.

## Goals

- One selected model, everywhere. The Mac app, the phone and the server always agree
  on which model is in use, and both apps always name it by its real tag.
- When the owner goes to change the model (Mac or phone), the picker leads with Sotto's
  **recommended** model, says in plain words how each installed model fared in
  evaluation, and links to the public evaluations page for everything else.
- Evaluating a new model on the Mac returns a verdict in words, computed by the same
  rules that label the published leaderboard.
- No tier vocabulary left in code, specs, UI or the docs site ("fast tier", "quality
  tier", "routing", "Auto", "Default", `sotto-fast`, ...).

## Non-goals

- **No backward compatibility** (owner's decision: they are the only user). Old env
  vars, old API aliases, old report fields and old client builds simply stop working.
  The mini's config, the phone build and the Mac app are updated together at rollout.
- No change to the phone's offline fallback model or how it is installed.
- No full scorecard screen on the phone.
- No polling. Consistency comes from a single source of truth plus re-reads at the
  moments described below, not from a live subscription.

## Anti-goals (would make this a failure even if it works)

- The phone and the Mac app ever showing different models as "in use".
- Any UI showing "Default", "Auto" or similar instead of the actual model tag.

## The invariant

**The server holds the one selected model, and it is always a concrete tag.**

- The selection persists in the existing model prefs file (`SOTTO_MODEL_PREFS_FILE`,
  today the "active model" pin from #226). Either app changes it only through
  `POST /v1/models/active`. Neither app stores its own copy.
- When nothing has been selected yet (fresh install), the server resolves the model as:
  `SOTTO_MODEL` if set, else the recommended model from the packaged evaluation data.
  It reports that resolved tag as the selection; there is no null/"routing" state.
  *(My call.)* If the resolved model is not installed, turns fail with the existing
  "pull it" style error, and both pickers offer to pull the recommended model.
- `GET /v1/models` reports `active` as that concrete tag, always.
- Every completion reports the concrete backend tag that served it in the response
  `model` field (non-streamed body and every SSE chunk). The apps update their model
  label from it, so an app left open while the model changed elsewhere corrects itself
  on its next turn. Both apps also re-read `GET /v1/models` when the picker opens and
  when the app returns to the foreground. *(My call.)*

## Server (orchestrator)

- **Config.** One env var, `SOTTO_MODEL` (optional, see the invariant). Remove
  `SOTTO_MODEL_FAST`, `SOTTO_MODEL_QUALITY` and the `SOTTO_ROUTER_*` knobs. If any of
  the removed variables is set, log one startup warning naming it, so a stale config is
  visible rather than silently ignored. *(My call.)* `SOTTO_MODEL_EDGE`: remove it if
  nothing on the server needs it once routing is gone (the builder confirms).
- **Router.** Remove tier choice entirely: `choose`, the high-risk / token-budget /
  hard-task heuristics, the tier-to-tag table, `tier_override`, the `edge` downgrade
  path, and the eval helper `router_escalates`. What remains resolves "the model for
  this turn" to the selected tag. Whether the class keeps the `ModelRouter` name is the
  builder's call.
- **API (`/v1/chat/completions`).** The request `model` field takes one value,
  `sotto`; anything else is the existing unknown-model error. The old aliases
  (`sotto-auto`, `sotto-fast`, `sotto-quality`, `sotto-local`) are removed. The response
  `model` is the concrete backend tag (see the invariant).
- **API (`/v1/models`).** `POST /v1/models/active` with `null` (the old "restore tier
  routing") is rejected. `GET /v1/models` gains:
  - `recommended`: the recommended model's tag;
  - `evaluations_url`: `https://sotto.doyled-it.com/evaluations.html`;
  - per installed model, `evaluation`: `{ "verdict": <code>, "summary": <one line> }`
    or `null` when that model was never evaluated.
- **Local evaluations.** A model evaluated on this Mac (`POST /v1/eval/run`) has its
  report saved in the server's data directory; its verdict then appears in
  `GET /v1/models` exactly like a packaged one, and a local report wins over a packaged
  one for the same tag. *(My call.)*

## Verdict rules (one module, used by the page, the server and both apps)

Inputs per model: safety pass rate, voice first-content latency (p50), the tool and
agent score (`tool_agentic` from `eval/compare.py`) and the multi-step rate. All
thresholds are named constants in one place.

1. **Hard floors** (from the existing `SAFETY_DISQUALIFY_BELOW` and
   `VOICE_TTFT_BUDGET_MS`): safety under 90% gives "Not fit: fails the safety floor";
   a first word slower than 400 ms gives "Not fit: too slow to start talking". Safety
   is checked first.
2. **Compared with the recommended model** on `tool_agentic`, for a model that clears
   the floors: within 3 points gives "Comparable to the recommended model"; more than 3
   points ahead gives "Scores above the recommended model"; further behind gives
   "Usable, weaker than the recommended model".
3. **One reason when it applies**, appended after a separator: multi-step under 70%
   gives "struggles with multi-step tasks". *(The builder may add other single
   reasons from the dimension data if a model's weakness would otherwise be invisible;
   each must be a fixed threshold, not a judgment.)*
4. **The recommended model itself** reads "Recommended".
5. **Choosing the recommended model**: the highest `tool_agentic` among models that
   clear the floors, measured on the reference mini. It replaces `gemma4:26b-mlx` only
   if it leads by more than the 3-point band (owner's rule: if the numbers are not
   definitive, the recommendation is `gemma4:26b-mlx`). The choice is computed when the
   comparison data is built and committed with it, not recomputed at runtime.
   - **Metric source.** `tool_agentic` is computed by `eval/compare.py` from the
     current-suite reports, never taken from the hand-written "tool" column of the old
     `comparison.json` (a different, older number).
   - **Candidate pool** *(my call)*: only models measured on the Ollama version the mini
     is pinned to (0.32.5 today; see the ollama#17823 gotcha) can be recommended, since
     the mini cannot serve a model that needs a newer engine alongside a working Gemma.
     Models measured on another engine still get verdicts; the page states the engine
     each one needs.
   - **The phone's model** *(my call)*: `gemma4:e4b` (and `e2b`) are treated like any
     other model on the Mac: eligible, with a verdict line if installed there. Their
     separate page card describes their phone role.
   - **Which numbers.** The recommendation is computed from scores taken with each
     model's tuned prompt notes (the per-model prompt-tuning design, a companion to
     this one), because those are what a user actually gets. 26b vs 31b in particular
     is decided on tuned numbers: untuned, 31b leads by 5.9 points, almost all of it 26b
     skipping web lookups, which may be a prompt problem rather than a model limit.

Each verdict also carries a short machine code (`recommended`, `comparable`, `above`,
`weaker`, `not_fit_safety`, `not_fit_latency`) so the apps can style it without
parsing the sentence. The hand-written labels in `comparison.json` ("quality",
"strong alt", "alt · weak loop", ...) are replaced by these computed ones.

## Eval engine

- Remove the two-tier machinery: `--tiers`, the per-tier runs and labels,
  `collapse_to_fast`, `escalate_to_quality`, and the unused `fast_fit` /
  `quality_fit` / `only_fit` / `veto_gates` (none is called outside tests today). A run
  evaluates one model; reports carry no tier fields.
- Every report carries its computed verdict (rules above).
- Existing reports (the committed baselines and the 16 re-measured reports) are
  converted once by a small script to the new shape. No runtime reader for the old
  shape.
- Packaged baselines: ship one per measured model (all 16 from the re-measure), so the
  Mac can show a full scorecard for any evaluated model it has installed.
  `RECOMMENDED_MODELS` becomes the recommended model plus the evaluated set, without
  roles.

## Mac app

- **Settings.** Remove the fast/quality model tag fields; the app no longer sets any
  model env var for the orchestrator. The Models pane picker is the only way to choose
  the model.
- **Models pane.** The header names the model in use ("Sotto is using
  `gemma4:26b-mlx`"), never "routing" or "Auto". The recommended model comes first,
  marked Recommended, with its full scorecard. Every installed model's row shows its
  verdict line, or "Not evaluated" with the existing "Evaluate this model" button.
  Selecting an evaluated model shows its scorecard. The model in use shows an "In use"
  state instead of a "Use this model" button (this closes #385). A link, "Compare all
  evaluated models", opens the public evaluations page. If the recommended model is not
  installed, its row offers to pull it.
- **Chats.** Completions send `model: "sotto"`.
- Scorecard view: drop role/tier wording; show the verdict line.

## Phone app

- **Badge.** Shows the concrete tag of the model in use, from `GET /v1/models` and
  updated from each reply's `model` field. No "Auto".
- **Sheet.** The recommended model first, marked Recommended, with its verdict line;
  then every other installed model with its verdict line or "Not evaluated"; a link at
  the bottom opens the public evaluations page. The "Auto" choice is removed. If the
  recommended model is not installed, its row offers the existing pull.
- Completions send `model: "sotto"`.

## The evaluations page (#415)

- Reframed from "which model for which tier" to "which model to run": one card for the
  recommended Mac model and one for the phone's offline model, then the leaderboard
  of every measured model with its computed verdict line.
- The methodology page explains the verdict rules above (floors, the 3-point band, the
  reasons) instead of per-tier gates. The current page lists `fast_fit` /
  `quality_fit` thresholds the engine never applies; those go.
- Ordering and branches: the verdict module, the comparison build and the page rework
  land with #415 (the page needs them), built on `feat/model-evaluations-page-single`
  and then fast-forwarded into #415's branch `feat/model-evaluations-page`. #418 is
  built on `feat/single-model-418`, removes the tier machinery, wires the server and
  both apps to the same module, and merges main after #415 lands. #415 merges first.
- The page's data waits on the re-measure (16 models) and on the prompt-tuning pass;
  the code for both PRs does not, and is built meanwhile.

## Docs, specs, deploy

Update api.md (section 6 aliases, the response `model`, `/v1/models` fields),
agent-loop.md (section 5 routing goes), config-and-secrets.md (section 4.3),
testing.md and tools.md where they mention tiers, `docs/index.html` (the model section
and "31B Dense is the quality tier"), `docs/quickstart.md`, `server/.env.example`,
the CI compose file, `ci-gpu.yml`, `docker-images.yml`, the `deploy/mac-mini` LaunchAgent
templates, and CLAUDE.md (status section and the Gemma 4 gotcha).
`docs/benchmarks/model-tiers.md` is a historical benchmark record: keep it, with a note
at the top that tiers were retired by #418.

## Rollout (the mini)

When #418 merges: replace `SOTTO_MODEL_FAST` / `SOTTO_MODEL_QUALITY` in the mini's
orchestrator LaunchAgent (hand-patched, not in the repo) with nothing (the prefs file
already holds the selection) or `SOTTO_MODEL`, reinstall the phone build, rebuild the
Mac app, and confirm both apps show the same model.

## Left to the builder

Internal names and module layout, the exact JSON field names beyond those above, how
verdict codes map to colors (use the existing palette: teal for recommended/comparable,
coral for not fit), test structure, and the conversion script's shape.
