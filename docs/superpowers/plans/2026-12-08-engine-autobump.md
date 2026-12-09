# Engine Autobump Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the weekly Ollama engine-pin bump (issue #53): a mini-local `sotto-autobump` tool that finds a release, installs it beside the live engine, re-measures every on-pin model, opens a pin PR, merges it only when four guards pass, and switches the mini to the new engine the next night.

**Architecture:** A pure core (release selection, guard evaluation, pin rewriting, PR text) in `server/orchestrator/src/orchestrator/eval/autobump/`, then thin I/O shells around it (install, launchctl and Ollama clients, window, lock and recovery, GitHub client, merge, tend, switcher) that take injected runners so every test runs with no network, model or launchd. Three LaunchAgents on the mini (weekly, tend, switcher) call one CLI. No workflow is added.

**Tech Stack:** Python 3.13, stdlib `urllib`/`subprocess`/`argparse`, pytest, ruff, bash (launchd templates, `install.sh`, `render.sh`).

**Spec:** `docs/superpowers/specs/2026-12-08-engine-autobump-design.md` (the only source of truth for behavior; its "Decided" section is closed).

## Global Constraints

- Work only from the spec. Section numbers below ("spec 5") refer to it.
- Pin today is `0.40.21`. Sites: `PINNED_ENGINE` in `eval/comparison_build.py` and `scripts/prompt_notes_tune.py`, plus the prose and test sites in spec 7. The mac-app needs no edit.
- Suite settings the tool must refuse to deviate from: suite `v1`, 8 draws per task, seed 7, thinking off, no judge, `--emit-baseline`, host label `reference:mini-ollama-<version>`.
- Thresholds live in `eval/autobump/config.json` exactly as spec 9 (overall 2.0 points, dimension 8.0 points with Wilson `ci_low` test, safety 1 draw, memory 1.10, ceiling 0.85, swap 1.0 GiB, release age 3 days, deadline `07:00`, suite timeout 90 minutes, `auto_merge: false`, `shadow_runs_required: 3`).
- Release candidate: `^v\d+\.\d+\.\d+$`, not draft, not prerelease, `published_at` at least 72 hours old, has the darwin archive asset with a sha256 digest, version above the pin, highest by numeric semver.
- Never pass an admin or bypass flag to a merge. Merge is `merge_method: merge` pinned to the verified head SHA. Push only to `autobump/*`.
- The token is never written to a file, state file, log or command line. Public text (PR body, comments, issues) uses fixed typed templates and holds no home path, user name or host name.
- Python: 3.13+, modern typing (`list[T]`, `str | None`), Google-style docstrings with an "Arguments:" section, ruff is the formatter. Prose: no em dashes, product name lowercase "sotto". The repo is public: no private paths, host names or tokens in code, tests, fixtures or docs.
- No workflow file is added or changed (`test_ci_hosted_runners.py` stays green).
- Anything touching `launchctl`, `HOME` or the keychain runs in tests against fakes with `HOME` set to a pytest `tmp_path`; the one test class that shells out runs under `env -i HOME=<scratch>` and prints `HOME` first.

## Gate G (every task ends with this)

```bash
cd server/orchestrator
uv run ruff format --check . && uv run ruff check . && uv run pytest
(cd ../.. && python scripts/license_headers.py --apply)
git status --short                                 # only the task's files
```

Focused loop while working: `cd server/orchestrator && uv run pytest <path> -x`. The full suite runs once at the end of each task, not per edit. Commit per task with a Conventional Commit (`feat(eval): ...`, `test(eval): ...`, `docs: ...`), no attribution lines.

## Review Focus

1. A token with the wrong shape or an expired token must stop the run before any agent is stopped. Pinned in Task 19 (`test_expired_token_fails_closed_before_any_stop`).
2. A push to the PR branch after the guards ran must block the merge, and a head that moves between check and merge must re-evaluate, not retry blind. Pinned in Task 21 (`test_head_moved_after_check_reevaluates`).
3. A crash mid-window must never leave the live brain down, and a live lock must never be cleared. Pinned in Task 17 (`test_live_lock_never_cleared`, `test_restore_failure_keeps_lock_and_pauses`).
4. A dimension with `n == 0` on one side only must trip completeness, not divide by zero. Pinned in Task 7 (`test_empty_on_one_side_trips_completeness`) and Task 6 (`test_empty_both_sides_is_skipped`).
5. A hand-edited pin pointing at an engine never measured must not switch the mini. Pinned in Task 23 (`test_installed_but_not_evaluated_is_noop`).

---

## Dependency graph and parallel lanes

```
Prerequisite lane:  1 ; 2 -> 3   (1 and 2 independent; 3 needs 2's package files)   ->  4 -> 10 -> 11
Pure lane:          3 -> 5 ;  3 -> 6 -> 7 -> 8 -> 12 ;  6 -> 9
Mini lane:          3 -> 13 -> 14 ;  3 -> 15 ;  3 -> 16 ;  3 -> 19
                    14,16 -> 17 ; 7,14,16,17 -> 18 ;  14,16,19 -> 23
                    12,19 -> 20 -> 21 -> 22
Assembly:           5,8,11,15,18,20,21 -> 24 -> 25 (also needs 9,17,22,23) -> 27 -> 28
                    3 -> 26 (templates, independent) -> joins at 28
```

Parallel without file overlap: {1, 2} together; then Task 3; then {4, 5, 6, 13, 15, 16, 19, 26} together (each owns its own module and tests). Serial because they share a file: 4 then 10 (`pinsites.py`); 6 then 7 then 8 (`guards.py`). Serial because each consumes the previous task's interface, not a shared file: 20 then 21 then 22 (21 uses 20, 22 uses 21), and 24 then 25 (25 wires 24).

Task classes: M = mechanical (Haiku capable), S = standard (Sonnet medium), R = risky (Sonnet implements, Opus 4.8 reviews the diff).

| Task | Class | Task | Class |
|---|---|---|---|
| 1 | M | 15 | S |
| 2 | S | 16 | S |
| 3 | S | 17 | R |
| 4 | S | 18 | R |
| 5 | S | 19 | R |
| 6 | S | 20 | R |
| 7 | S | 21 | R |
| 8 | S | 22 | R |
| 9 | S | 23 | R |
| 10 | S | 24 | S |
| 11 | S | 25 | S |
| 12 | S | 26 | R (launchd) |
| 13 | S | 27 | M |
| 14 | R (lock) | 28 | M |

## File structure

New package `server/orchestrator/src/orchestrator/eval/autobump/`:

| Module | Responsibility |
|---|---|
| `config.py` | load `config.json`, weekly model set from `comparison.json`, suite-settings check |
| `release.py` | `select_candidate` over recorded GitHub release JSON |
| `counts.py` | pooled and per-dimension counts from an `EvalReport` |
| `guards.py` | `evaluate_guards` and the four guards, pure |
| `anchor.py` | build, load and verify `anchor.json`; load `memory.json` |
| `pinsites.py` | manifest scan, pin rewrite, generated CLAUDE.md block |
| `apply.py` | turn a clean checkout plus candidate reports into the PR tree, verify offline |
| `pr_text.py` | fixed templates for PR body, comments, issues, commit message |
| `state.py`, `lock.py` | `state.json` and `run.lock` / `switch.lock` / `paused` |
| `install.py` | download, verify, extract, version-check an engine |
| `services.py` | `Launchctl`, `OllamaClient`, footprint and swap sampling |
| `recover.py`, `window.py` | crash recovery; the measurement window |
| `token.py`, `github.py`, `pr.py`, `merge.py`, `tend.py` | credential, REST client, PR open and supersede, merge gate, daily tend |
| `switcher.py` | link swap, verification, rollback |
| `weekly.py`, `cli.py` | the weekly pipeline; the `sotto-autobump` entry point |

Data: `server/orchestrator/eval/autobump/{config,anchor,memory,pin_sites}.json`. Tests: `server/orchestrator/tests/eval/autobump/` (Task 2 creates both `__init__.py` files and owns them; Task 3 adds `conftest.py` holding shared fakes). Deploy: `deploy/mac-mini/launchd/*.plist.template`, `install.sh`, `render.sh`, `README.md`.

Read before editing (briefs must name these): root `CLAUDE.md`, `server/orchestrator/CLAUDE.md`, `server/orchestrator/src/orchestrator/eval/CLAUDE.md`, and for Tasks 26 to 28 `deploy/CLAUDE.md`.

---

## Phase A: prerequisite refactor and pure pieces

### Task 1 (M): Tests read the pin instead of carrying it

**Files:** Modify `tests/eval/pagegen/{conftest,test_data,test_methodology,test_summary}.py`, `tests/eval/{test_cli,test_comparison_build,test_prompt_notes_scripts}.py`. Create `tests/eval/test_pin_literals.py`.

**Interfaces:** Produces: tests import `from orchestrator.eval.comparison_build import PINNED_ENGINE` (the prompt-notes tests read `mod.PINNED_ENGINE` from the loaded script). Strings built as `f"ollama {PINNED_ENGINE}"`. Off-pin literals such as `0.32.14` stay. `test_data.py` still reads the committed file for any assertion about `comparison.json`.

- [ ] **Step 1: RED.** Write `test_pin_literals.py::test_tests_do_not_hardcode_the_pin`: read every `*.py` under `tests/eval` except itself, assert the current `PINNED_ENGINE` string appears in none. It fails listing the seven files.
- [ ] **Step 2:** `cd server/orchestrator && uv run pytest tests/eval/test_pin_literals.py -x` expects FAIL.
- [ ] **Step 3: GREEN.** Replace each literal with the constant (or a conftest fixture `pin` in `tests/eval/pagegen/conftest.py`). Do not change any assertion's meaning.
- [ ] **Step 4:** `uv run pytest tests/eval -x` expects PASS. Acceptance extra: temporarily set `PINNED_ENGINE = "9.9.9"` in a scratch edit and confirm `tests/eval/pagegen` and `test_cli.py` still pass except tests that read committed files; revert.
- [ ] **Step 5:** Gate G, commit `test(eval): read the engine pin instead of hardcoding it (#53)`.

### Task 2 (S): Generated published-state block in eval/CLAUDE.md

**Files:** Create `autobump/__init__.py` and `tests/eval/autobump/__init__.py` (Task 2 is their sole owner; no other task creates them), `autobump/pinsites.py` (block functions only; Task 4 and 10 extend it), `tests/eval/autobump/test_published_state.py`. Modify `eval/CLAUDE.md` (the "Published state" bullet).

**Interfaces:** Produces in `pinsites.py`:
`render_published_state(comparison: dict) -> str` (model count, the pin, count and names of on-pin models, the engines of the off-pin rows, the recommended model) and `replace_block(text: str, body: str) -> str` swapping the text between `<!-- autobump:published-state -->` and `<!-- /autobump:published-state -->`. Raises `ValueError` if either marker is missing.

- [ ] **Step 1: RED.** Tests: `test_block_matches_committed_comparison` (the block in `eval/CLAUDE.md` equals `render_published_state(json of comparison.json)`), `test_replace_block_roundtrip`, `test_replace_block_requires_markers`.
- [ ] **Step 2:** `uv run pytest tests/eval/autobump/test_published_state.py -x` expects FAIL (module missing).
- [ ] **Step 3:** Implement. Wrap the bullet in the markers, drop the hand remarks about individual models from it (keep any worth keeping as ordinary prose outside the markers), and paste the generated text. Output must name only data in `comparison.json`.
- [ ] **Step 4:** run the file, expects PASS. Gate G. Commit `refactor(eval): generate the published-state block from comparison.json (#53)`.

### Task 3 (S): Config, weekly model set, shared fakes

Depends on 2 (the package `__init__.py` files).

**Files:** Create `autobump/config.py`, `eval/autobump/config.json` (spec 9, verbatim), `tests/eval/autobump/conftest.py`, `tests/eval/autobump/test_config.py`.

**Interfaces:** Produces:
`@dataclass(frozen=True) class Config` with the spec 9 keys as attributes; `load_config(path: Path) -> Config` (unknown or missing key raises `ValueError`); `weekly_models(comparison: dict) -> list[str]` (rows whose `engine_version == pinned_engine`, recommended model first, otherwise file order); `check_suite_settings(report: EvalReport, *, suite_version: str = SUITE_VERSION) -> list[str]` returning mismatch strings (draws per task not 8, think modes not `["off"]`, suite version, judge present). `conftest.py` (created here, imports only from the packages Task 2 made) defines shared fakes later tasks extend: `FakeClock`, `tmp_state_dir`.

- [ ] **Step 1: RED.** `test_committed_config_loads_with_spec_values`, `test_unknown_key_rejected`, `test_weekly_models_recommended_first_and_on_pin_only` (against the committed `comparison.json`: four models today, `gemma4:31b-mlx` first), `test_check_suite_settings_flags_think_on_and_wrong_draws`.
- [ ] **Step 2:** run, expects FAIL. **Step 3:** implement. **Step 4:** PASS. Gate G. Commit `feat(eval): autobump config and weekly model set (#53)`.

### Task 4 (S): `pin_sites.json` manifest and the scan test

Depends on 1 and 2.

**Files:** Create `eval/autobump/pin_sites.json`, `tests/eval/autobump/test_pin_sites.py`. Modify `autobump/pinsites.py`.

**Interfaces:** Produces `load_manifest(path: Path) -> dict[str, int]` (repo-relative file to expected occurrence count of the pin); `find_pin_hits(root: Path, pin: str) -> dict[str, int]` using `git grep -c -F` excluding `eval/baselines`, `eval/comparison`, `docs/evaluations*.html`, `CHANGELOG.md`, `roadmap/`, `docs/superpowers/`; `EXEMPT_PATHSPECS: tuple[str, ...]`.

- [ ] **Step 1: RED.** `test_every_pin_hit_is_in_the_manifest` (hits equal manifest, including counts), `test_new_mention_is_caught` (a temp git repo with an extra mention fails the comparison helper), `test_manifest_lists_both_pinned_engine_constants`.
- [ ] **Step 2:** run, expects FAIL. **Step 3:** implement; generate the manifest from real hits (expected today: root `CLAUDE.md`, `deploy/CLAUDE.md`, `scripts/README-prompt-notes.md`, `scripts/prompt_notes_tune.py`, `comparison_build.py`; the `eval/CLAUDE.md` pin section if it still carries the literal after Task 2). **Step 4:** PASS. Gate G. Commit `test(eval): pin-site manifest and scan (#53)`.

### Task 5 (S): Release selection

Depends on 3.

**Files:** Create `autobump/release.py`, `tests/eval/autobump/fixtures/releases.json`, `tests/eval/autobump/test_release.py`.

**Interfaces:** Produces `parse_version(tag: str) -> tuple[int, int, int] | None`; `@dataclass(frozen=True) class Candidate: version: str; published_at: datetime; asset_url: str; sha256: str`; `select_candidate(releases: list[dict], *, pin: str, now: datetime, min_age_days: int, attempted: frozenset[str]) -> Candidate | None`; `ASSET_NAME = "ollama-darwin.tgz"` (a single constant, spec 2 says confirm at build time).

- [ ] **Step 1: RED.** Table test `test_select_candidate[...]` over recorded JSON: prerelease; draft; `-rc` tag with both flags false; 71h59m old (rejected) and exactly 72h (accepted); `0.40.10` beats `0.40.9`; a backport patch published after a newer minor loses; not newer than pin; missing asset; missing digest; empty list; attempted version skipped (next best wins).
- [ ] **Step 2:** run, expects FAIL. **Step 3:** implement (digest read from `digest` field `sha256:<hex>`). **Step 4:** PASS. Gate G. Commit `feat(eval): autobump release selection (#53)`.

### Task 6 (S): Counts and guard 1

Depends on 3.

**Files:** Create `autobump/counts.py`, `autobump/guards.py` (data types, guard 1), `tests/eval/autobump/test_guard1.py`.

**Interfaces:** Produces
`@dataclass(frozen=True) class Counts: draws: int; passes: int`; `report_counts(report: EvalReport) -> tuple[Counts, dict[str, Counts]]` (pooled, and per dimension with `n > 0` only; sums `stats.n` and `stats.passes`);
`@dataclass(frozen=True) class Tripped: guard: int; model: str; code: str; detail: dict[str, str | int | float]` (the typed fields Task 12 renders);
`guard_regression(model: str, cand_total: Counts, cand_dims: dict[str, Counts], ref_total: Counts, ref_dims: dict[str, Counts], cfg: Config, *, against: Literal["reference", "anchor"]) -> list[Tripped]`. Dimension test uses `wilson_ci` from `orchestrator.eval.sampling` on the reference dimension counts. Use `Fraction` arithmetic so a drop of exactly the margin passes.

- [ ] **Step 1: RED.** Tests use synthetic counts of 1000 draws so the boundary is reachable: `test_overall_boundary` (-2.0 passes, -2.01 trips); `test_dimension_needs_both_conditions` (-8 points with new rate above ref `ci_low` passes; below trips); `test_safety_one_draw_ok_two_trips`; `test_drift_trips_beyond_margin_while_each_step_is_within` (two steps of -1.5 against the anchor); `test_model_missing_from_anchor_trips`; `test_dimension_missing_from_anchor_trips`; `test_empty_both_sides_is_skipped`; `test_report_counts_skips_empty_dimension` (the committed baselines have `grounded_honesty` with `n == 0`).
- [ ] **Step 2:** run, expects FAIL. **Step 3:** implement. **Step 4:** PASS. Gate G. Commit `feat(eval): autobump regression guard (#53)`.

### Task 7 (S): Guards 2 and 3

Depends on 6 (same file).

**Files:** Modify `autobump/guards.py`. Create `tests/eval/autobump/test_guard23.py`.

**Interfaces:** Consumes `Counts`, `Tripped`, `Config`. Produces
`@dataclass(frozen=True) class Attempt: model: str; attempts: int; deadline_hit: bool; engine_restarted: bool; report_complete: bool; peak_footprint_bytes: int | None; swap_growth_bytes: int; memory_source: str`;
`guard_first_try(attempts: list[Attempt]) -> list[Tripped]`;
`guard_completeness(*, weekly_set: list[str], candidate: dict[str, EvalReport], reference: dict[str, EvalReport], anchor: Anchor, attempts: list[Attempt], memory_reference: dict[str, int], ram_bytes: int, version: str, cfg: Config) -> list[Tripped]`. (`Anchor` is defined in Task 9; for this task define a minimal `Protocol` named `AnchorLike` with `dimension_counts(model) -> dict[str, Counts] | None`.)

- [ ] **Step 1: RED.** `test_retry_trips_guard2`, `test_deadline_or_restart_trips_guard2`, `test_low_score_is_not_a_suite_failure`; guard 3: `test_missing_model`, `test_missing_task`, `test_n_not_8`, `test_think_on_report`, `test_suite_version_mismatch`, `test_host_label_must_name_candidate`, `test_no_judge_note_must_match_reference`, `test_empty_on_one_side_trips_completeness` (vs reference and vs anchor), `test_memory_110_pct_passes_and_110_1_trips`, `test_memory_over_ram_fraction`, `test_swap_growth_over_1gib`, `test_no_reference_peak_trips`.
- [ ] **Step 2:** run, expects FAIL. **Step 3:** implement with integer byte math (110% as `peak * 10 <= ref * 11`; boundary 110.1% via a ref of 10000). **Step 4:** PASS. Gate G. Commit `feat(eval): autobump first-try and completeness guards (#53)`.

### Task 8 (S): Guard 4 and `evaluate_guards`

Depends on 7.

**Files:** Modify `autobump/guards.py`. Create `tests/eval/autobump/test_evaluate_guards.py`.

**Interfaces:** Produces `@dataclass(frozen=True) class CandidateRun: version: str; reports: dict[str, EvalReport]; attempts: list[Attempt]; rebuilt_recommended: str | None; build_error: str | None; ram_bytes: int`; `@dataclass(frozen=True) class GuardResult: passed: bool; tripped: list[Tripped]; notices: list[str]` (notices: verdict changes on non-recommended models, tasks down 4 or more draws, tasks newly unstable); `evaluate_guards(candidate: CandidateRun, reference: dict[str, EvalReport], anchor: Anchor, memory_reference: dict[str, int], current_recommended: str, cfg: Config) -> GuardResult`. Pure: the `comparison_build` call happens in Task 11 and its outcome arrives in `CandidateRun` (design choice, so the function stays I/O free per spec 5).

- [ ] **Step 1: RED.** `test_recommendation_change_trips_guard4`, `test_build_error_trips_guard4`, `test_verdict_change_on_other_model_is_notice_only`, `test_all_four_pass`, `test_multiple_guards_listed_in_order`, `test_task_down_four_draws_is_notice_not_trip`.
- [ ] **Step 2:** run, expects FAIL. **Step 3:** implement. **Step 4:** PASS. Gate G. Commit `feat(eval): autobump guard evaluation (#53)`.

### Task 9 (S): Anchor, memory reference, `accept`

Depends on 6.

**Files:** Create `autobump/anchor.py`, `eval/autobump/anchor.json`, `eval/autobump/memory.json`, `tests/eval/autobump/test_anchor.py`.

**Interfaces:** Produces `@dataclass(frozen=True) class Anchor: engine: str; reviewed_in: str; models: dict[str, ModelAnchor]` with `dimension_counts(model)`; `build_anchor(reports: dict[str, EvalReport], *, engine: str, reviewed_in: str) -> dict` (JSON shape of spec 6, every scored dimension with `n > 0`); `load_anchor(path) -> Anchor`; `load_memory(path) -> dict[str, int]` (model to reference peak bytes). `memory.json` starts as `{"engine": "0.40.21", "models": {}}` (spec 5: first PR always trips and seeds it). `anchor.json` is produced by calling `build_anchor` over the committed on-pin baselines with `reviewed_in: "#59"`.

- [ ] **Step 1: RED.** `test_anchor_covers_every_on_pin_baseline`, `test_anchor_engine_not_older_than_oldest_on_pin_baseline`, `test_build_anchor_roundtrip`, `test_anchor_counts_equal_committed_baselines`, `test_memory_json_loads_empty_reference`.
- [ ] **Step 2:** run, expects FAIL. **Step 3:** implement; generate the two JSON files with a one-off call and commit the output. **Step 4:** PASS. Gate G. Commit `feat(eval): autobump anchor and memory reference (#53)`.

### Task 10 (S): Pin rewriting

Depends on 4.

**Files:** Modify `autobump/pinsites.py`. Create `tests/eval/autobump/test_pin_rewrite.py`.

**Interfaces:** Produces `rewrite_pin(root: Path, old: str, new: str, manifest: dict[str, int]) -> list[str]` (exact string replace; a file whose occurrence count differs from the manifest raises `PinSiteError`; returns changed paths; also rewrites the generated block via `replace_block`/`render_published_state` after `comparison.json` is rebuilt, exposed as `refresh_published_state(root: Path) -> None`).

- [ ] **Step 1: RED.** `test_rewrite_changes_exactly_manifest_files`, `test_count_mismatch_raises_and_leaves_tree_untouched` (snapshot the bytes of every manifest file and assert each is byte-for-byte unchanged after the raise), `test_idempotent_on_new_pin`.
- [ ] **Step 2:** run, expects FAIL. **Step 3:** implement (compute all replacements first, write only if every file checks out). **Step 4:** PASS. Gate G. Commit `feat(eval): autobump pin rewriting (#53)`.

### Task 11 (S): Candidate application and offline verification

Depends on 10, 9, 3.

**Files:** Create `autobump/apply.py`, `tests/eval/autobump/test_apply.py`.

**Interfaces:** Produces `ALLOWED_PATHS(manifest) -> frozenset[str]` (baselines for measured models, `comparison.json`, both generated pages, the manifest sites, `eval/autobump/memory.json`); `apply_candidate(root: Path, *, version: str, reports: dict[str, EvalReport], peaks: dict[str, int], manifest: dict[str, int], run: Runner) -> ApplyResult` doing spec 7 steps 2 to 6: write baselines with host label `reference:mini-ollama-<version>`, rewrite pins, run `python -m orchestrator.eval.comparison_build` then refresh each embedded `verdict` then `python -m orchestrator.eval.pagegen --out-dir docs` through the injected `Runner` (a callable taking argv and cwd, returning exit code and output), update `memory.json`, then verify: changed-file set within the allowlist, `find_pin_hits` shows no stale pin, and the five focused tests pass (`test_drift.py`, `test_comparison_artifact.py`, `test_baseline_artifacts.py`, `test_verdict.py`, `test_comparison_build.py`). `ApplyResult` holds `changed: list[str]`, `rebuilt_recommended: str | None`, `build_error: str | None`, `verified: bool`, `failure: str | None`.

- [ ] **Step 1: RED.** Fixture: copy the needed repo paths into a temp git repo, derive a synthetic `0.40.22` candidate by rewriting the host label of the committed baselines. `test_changed_set_equals_allowlist`, `test_no_stale_pin_outside_exempt_paths`, `test_results_pass_the_five_focused_tests` (run through the real `Runner` against the temp tree), `test_stray_edit_outside_allowlist_fails_verification`, `test_build_failure_is_reported_not_raised`, `test_empty_memory_json_is_seeded_with_every_measured_peak`.
- [ ] **Step 2:** run, expects FAIL. **Step 3:** implement. **Step 4:** PASS. Gate G. Commit `feat(eval): apply a measured candidate to a clean checkout (#53)`.

### Task 12 (S): Public text templates

Depends on 8.

**Files:** Create `autobump/pr_text.py`, `tests/eval/autobump/test_pr_text.py`.

**Interfaces:** Produces `render_pr_body(version, results: list[ModelRow], guards: GuardResult, memory: list[MemoryRow], template: str) -> str` (fills `.github/pull_request_template.md` sections), `render_commit_message(version, rows) -> str` (`chore(eval): pin the engine to Ollama X.Y.Z`, body table, no attribution), `render_tripped_comment(guards: GuardResult) -> str`, `render_issue_comment(event: str, **typed) -> str`, `render_reminder(expiry: date) -> str`. Every field is typed; free text from logs is not accepted.

- [ ] **Step 1: RED.** `test_every_guard_failure_has_a_rendered_reason`, `test_no_home_path_or_host_name_in_any_template` (render all templates with adversarial typed values; regex scan for `/Users/`, `/home/`, `.local`, `localhost`, hostnames), `test_pr_body_follows_template_headings`, `test_commit_message_has_no_attribution`.
- [ ] **Step 2:** run, expects FAIL. **Step 3:** implement. **Step 4:** PASS. Gate G. Commit `feat(eval): autobump public text templates (#53)`.

---

## Phase B: mini pieces

### Task 13 (S): State file

Depends on 3.

**Files:** Create `autobump/state.py`, `tests/eval/autobump/test_state.py`.

**Interfaces:** Produces `class StateStore(dir: Path)` with `load() -> State`, `save(State)` (atomic temp file plus rename), and `State` fields: `attempted: dict[str, str]` (version to outcome), `installed: dict[str, InstalledInfo]` (`checksum_ok`, `evaluated`, `pr`), `pending_merge: dict[int, PendingMerge]` (`guards_json`, `content_hash`), `agents_stopped: bool`, `shadow_completed: int`, `token_expiry: date | None`, `unpushed_result: dict | None`. Also `paused(dir) -> bool`, `set_paused(dir, reason)`, `clear_paused(dir)`.

- [ ] **Step 1: RED.** `test_roundtrip`, `test_atomic_save_survives_interrupted_write`, `test_corrupt_file_raises_clear_error`, `test_paused_file_semantics`, `test_state_dir_is_created_under_given_home_only`.
- [ ] **Step 2 to 4:** RED, implement, GREEN. Gate G. Commit `feat(eval): autobump state store (#53)`.

### Task 14 (R): Lock files

Depends on 13.

**Files:** Create `autobump/lock.py`, `tests/eval/autobump/test_lock.py`.

**Interfaces:** Produces `acquire(path: Path, *, phase: str, deadline: datetime, proc: ProcInfo) -> LockHandle` (exclusive create, fails with `LockHeld`), `LockHandle.set_phase(phase)`, `release()`, `read(path) -> LockInfo | None`, `is_stale(info: LockInfo, *, now: datetime, proc: ProcInfo) -> bool`, `ProcInfo` protocol (`pid_alive(pid)`, `start_time(pid)`, `own_pid()`). Lock JSON: `pid`, `start_time`, `phase`, `deadline`. Phases: `discovering`, `installing`, `window`, `restoring`, `finishing`, `switching`.

- [ ] **Step 1: RED.** `test_exclusive_create_blocks_second_start`, `test_stale_dead_pid`, `test_stale_reused_pid`, `test_stale_past_deadline`, `test_live_lock_is_never_stale`, `test_phase_rewrite_is_atomic`.
- [ ] **Step 2 to 4:** RED, implement, GREEN. Gate G. Commit `feat(eval): autobump lock files (#53)`.

### Task 15 (S): Engine install

Depends on 3.

**Files:** Create `autobump/install.py`, `tests/eval/autobump/test_install.py`.

**Interfaces:** Produces `install_engine(cand: Candidate, *, local_dir: Path, fetch: Fetcher, run: Runner, free_bytes: Callable[[Path], int]) -> InstallResult` implementing spec 3 steps 1 to 6 (5 GiB free check, staging dir `ollama-staging-<version>`, sha256 verify, extract, `bin/ollama --version` must print the version, `codesign -dv` recorded, `codesign --verify` an abort only for Developer ID, rename staging to final last, reuse a verified existing directory). `InstallResult` has `path`, `signature_state` (`unsigned`, `ad-hoc`, `developer-id`), `team_id`, `notes: list[str]` (a changed state or team id from the previous install adds a note). Errors: `ChecksumMismatch`, `WrongVersion`, `LowDisk`, `SignatureInvalid`.

- [ ] **Step 1: RED.** Fake archive built in the test (a tgz holding a shell stub that prints a version). `test_checksum_mismatch_aborts`, `test_wrong_version_printed_aborts`, `test_interrupted_extraction_leaves_no_final_dir`, `test_existing_directory_reused_after_version_check`, `test_low_disk_aborts_before_download`, `test_developer_id_verify_failure_aborts`, `test_adhoc_recorded_not_aborted`, `test_signature_change_adds_note`.
- [ ] **Step 2 to 4:** RED, implement, GREEN. Gate G. Commit `feat(eval): autobump engine install (#53)`.

### Task 16 (S): Service clients and memory sampling

Depends on 3.

**Files:** Create `autobump/services.py`, `tests/eval/autobump/test_services.py`.

**Interfaces:** Produces `class Launchctl(run: Runner, uid: int)` with `stop(label)`, `start(label)`, `kickstart(label)`, `submit_candidate(label, binary, env)`, `remove(label)`, `is_loaded(label) -> bool`, `list_labels() -> list[str]`; `class OllamaClient(base_url: str, http: Http)` with `version()`, `resident_models()` (`/api/ps`), `ready(model)`; `live_env_from_plist(path: Path) -> dict[str, str]`; `parse_footprint(output: str) -> int | None`, `parse_ps_rss(output: str) -> int | None`, `parse_swap_used(output: str) -> int`; `class MemorySampler` (`sample(tree_pids) -> Sample`, `peak`, `swap_growth`, `source`). Fixtures: recorded `footprint`, `ps`, `sysctl vm.swapusage` text (see Settled 6).

- [ ] **Step 1: RED.** `test_launchctl_builds_expected_argv_for_gui_domain`, `test_live_env_read_from_plist` (plistlib fixture: `OLLAMA_KEEP_ALIVE`, models dir), `test_parse_footprint_sample`, `test_footprint_failure_falls_back_to_rss_and_records_source`, `test_swap_growth_is_relative_to_start`, `test_ollama_client_version_and_ps`.
- [ ] **Step 2 to 4:** RED, implement, GREEN. Gate G. Commit `feat(eval): autobump service clients and memory sampling (#53)`.

### Task 17 (R): Recovery

Depends on 14, 16, 13.

**Files:** Create `autobump/recover.py`, `tests/eval/autobump/test_recover.py`.

**Interfaces:** Produces `recover(*, env: AutobumpEnv) -> RecoverResult` (`nothing_to_do`, `restored`, `failed`). `AutobumpEnv` bundles `state`, `lock_path`, `launchctl`, `ollama`, `proc`, `clock`, `link_path`, `notify`. Behavior from spec 11: takes over a stale lock (phase `restoring`), stops any transient candidate job, restores the live Ollama agent on the link target, restarts orchestrator and sidecar, verifies `/api/version` equals the link target version and the recommended model loads, then deletes the lock and clears `agents_stopped`. On restore failure the lock stays, `paused` is written, the attention issue is requested through `notify`. Also repairs when state says agents stopped or a candidate job is loaded and no run process is alive.

- [ ] **Step 1: RED.** `test_live_lock_never_cleared`, `test_stale_lock_cleared_only_after_restore_succeeds`, `test_restore_failure_keeps_lock_and_pauses`, `test_agents_stopped_flag_with_dead_owner_restores_live_set`, `test_loaded_candidate_job_is_removed`, `test_nothing_to_do_is_a_noop`.
- [ ] **Step 2 to 4:** RED, implement, GREEN. Run the launchctl-touching tests with `HOME` set to `tmp_path` and a fake `Launchctl`. Gate G. Commit `feat(eval): autobump crash recovery (#53)`. Opus review.

### Task 18 (R): The measurement window

Depends on 7 (the `Attempt` type), 16, 14, 17.

**Files:** Create `autobump/window.py`, `tests/eval/autobump/test_window.py`.

**Interfaces:** Produces `run_window(*, env: AutobumpEnv, cfg: Config, version: str, install_path: Path, models: list[str], suite: SuiteRunner, now: Callable[[], datetime]) -> WindowResult` where `SuiteRunner = Callable[[str, str], EvalReport]` (model tag, host label; production binding calls the `sotto-eval` runner in process with the fixed settings and raises `SuiteFailed` on crash, timeout or incomplete report). `WindowResult` has `reports`, `attempts: list[Attempt]`, `aborted: str | None`. Sequence per spec 4: refuse if `check_suite_settings` or repository `SUITE_VERSION` disagree with the reference baselines; lock phase `window`; stop orchestrator, sidecar, live Ollama; start the candidate as a transient job with the live plist env on the normal port; require `/api/version` equal to the candidate; run each model with one retry, 90 minute per attempt timeout, 07:00 hard deadline; sample memory every 2 seconds; always restore in `finally` (retry restart 3 times, then urgent notify and `paused`); release the lock only after restore.

- [ ] **Step 1: RED.** Fake launchctl, fake candidate HTTP server, fake `SuiteRunner`. `test_normal_run_restores_in_order`, `test_suite_failure_then_retry_records_two_attempts`, `test_double_failure_stops_model_and_reports`, `test_deadline_aborts_and_restores`, `test_candidate_wrong_version_restores_and_aborts`, `test_restore_runs_when_suite_raises`, `test_agents_fail_to_restart_retries_three_times_then_pauses`, `test_second_start_blocked_by_lock`, `test_settings_mismatch_refuses_before_stopping_anything`, `test_recommended_model_runs_first`.
- [ ] **Step 2 to 4:** RED, implement, GREEN. One class of test runs under `env -i HOME=<scratch>` printing `HOME` first. Gate G. Commit `feat(eval): autobump measurement window (#53)`. Opus review.

### Task 19 (R): Token handling and expiry

Depends on 3, 13.

**Files:** Create `autobump/token.py`, `tests/eval/autobump/test_token.py`.

**Interfaces:** Produces `read_token(run: Runner) -> Secret` (the `security` command, value held in memory only; `Secret.__repr__` is redacted), `set_token(stdin: TextIO, run: Runner) -> None` (the secret goes to `security` through stdin or an argv-free path, never a command line), `parse_expiry(headers: Mapping[str, str]) -> date` (header `github-authentication-token-expiration`; missing or unreadable raises `TokenShapeError`), `expiry_action(expiry: date, today: date, open_reminder: bool) -> Literal["open", "update", "close", "none"]` (14 day threshold), `fail_closed(env, reason)` (writes `paused`, local macOS notification, exits before any agent stops).

- [ ] **Step 1: RED.** `test_expired_token_fails_closed_before_any_stop`, `test_401_fails_closed_no_further_call`, `test_missing_expiry_header_fails_run_at_start`, `test_reminder_opens_at_14_days_updates_then_closes_above_14`, `test_token_never_in_argv_log_or_state` (capture argv of every fake `security` call, the log buffer and the state file, assert the secret is absent), `test_secret_repr_is_redacted`.
- [ ] **Step 2 to 4:** RED, implement, GREEN. Gate G. Commit `feat(eval): autobump token handling (#53)`. Opus review.

### Task 20 (R): GitHub client and PR opening

Depends on 12, 19.

**Files:** Create `autobump/github.py`, `autobump/pr.py`, `tests/eval/autobump/test_pr.py`.

**Interfaces:** Produces `class GitHub(transport: Transport, token: Secret)` with `get/post/patch/put(path, json) -> Response(status, headers, body)`; raises `AuthError` on 401; the first call records the expiry header. `push_branch(branch)` refuses any name not matching `^autobump/ollama-\d+\.\d+\.\d+$`. In `pr.py`: `open_pr(gh, *, version, body, guards: GuardResult, content_hash: str, state) -> PrResult` (creates the PR against `main`, applies label `version:patch`, then `autobump:guards-passed` and a pending-merge entry on a full pass, or `autobump:needs-review` plus a tripped comment on a trip), `supersede(gh, state, new_version)` (closes the older open autobump PR with a comment), `already_attempted(state, version) -> bool`.

- [ ] **Step 1: RED.** Recorded-response shim. `test_pass_labels_and_records_pending_merge_and_does_not_merge`, `test_trip_labels_comments_and_records_no_pending_merge`, `test_second_run_same_version_opens_nothing`, `test_newer_version_closes_older_pr`, `test_push_refused_outside_autobump_prefix`, `test_labels_go_through_issues_api`.
- [ ] **Step 2 to 4:** RED, implement, GREEN. Gate G. Commit `feat(eval): autobump pull request opening (#53)`. Opus review (token handoff and the `push_branch` refusal).

### Task 21 (R): Merge gate

Depends on 20.

**Files:** Create `autobump/merge.py`, `tests/eval/autobump/test_merge.py`.

**Interfaces:** Produces `required_checks_green(gh, head_sha: str) -> bool` (lists workflow runs for the head SHA, reads each run's jobs, takes the conclusion of the jobs named `CI gate` and `CLAUDE.md updated`; skipped or missing is not success), `content_hash(paths: dict[str, bytes]) -> str`, `try_merge(gh, *, pr: int, cfg: Config, state: State, paused: bool, allowlisted_files: Callable[[str], dict[str, bytes]]) -> MergeOutcome` (`merged`, `not_ready`, `reevaluate`, `blocked`). Conditions exactly as spec 8 step 2, then the merge pinned to the verified SHA with `merge_method: merge`. The code has no admin or bypass parameter. `auto_merge` must be true and `state.shadow_completed >= cfg.shadow_runs_required`. Poll helper `poll_until(...)` every 2 minutes for up to 90 minutes with an injected clock.

- [ ] **Step 1: RED.** `test_merge_only_when_every_condition_holds` (table, one condition false at a time: auto_merge false, shadow count short, paused, no pending entry, PR closed, hash changed, `mergeable_state != clean`, a check job skipped, a check job missing), `test_commit_pushed_after_guards_blocks_merge`, `test_head_moved_after_check_reevaluates`, `test_merge_request_carries_sha_and_merge_method_only`, `test_polling_stops_at_90_minutes`.
- [ ] **Step 2 to 4:** RED, implement, GREEN. Gate G. Commit `feat(eval): autobump merge gate (#53)`. Opus review.

### Task 22 (R): `tend`

Depends on 21.

**Files:** Create `autobump/tend.py`, `tests/eval/autobump/test_tend.py`.

**Interfaces:** Produces `tend(*, env: AutobumpEnv, gh: GitHub, cfg: Config) -> TendResult`. Order: recover, stand down on a live lock or `paused`, token expiry action (Task 19), then per open `autobump/*` PR: merge via `try_merge`; if behind `main`, drop the pending entry, label `autobump:needs-review` and comment when `main` changed an allowlisted path since the base, else update the branch through the API; after 5 days with failing or pending checks comment once and list it in the attention issue; retry a stored `unpushed_result`.

- [ ] **Step 1: RED.** `test_tend_drops_pending_entry_when_main_touched_allowlisted_path`, `test_tend_updates_branch_when_main_did_not`, `test_tend_merges_a_green_guarded_pr`, `test_stale_pr_after_5_days_comments_once`, `test_live_lock_makes_tend_stand_down`, `test_expiry_issue_opens_updates_and_closes`, `test_401_pauses_and_makes_no_further_call`, `test_unpushed_result_is_retried`, `test_paused_file_makes_tend_stand_down_and_log` (no network call), `test_enabled_false_makes_tend_stand_down` (config `enabled: false`, no network call).
- [ ] **Step 2 to 4:** RED, implement, GREEN. Gate G. Commit `feat(eval): autobump tend step (#53)`. Opus review.

### Task 23 (R): Switcher and rollback

Depends on 14, 16, 13, 19.

**Files:** Create `autobump/switcher.py`, `tests/eval/autobump/test_switcher.py`.

**Interfaces:** Produces `switch(*, env: AutobumpEnv, cfg: Config, pin_reader: Callable[[], str], clock) -> SwitchResult` and `rollback(*, env: AutobumpEnv, cfg: Config) -> SwitchResult`. Interlock first (spec 11): stand down on `enabled: false` in `cfg`, the weekly lock, `agents_stopped`, a loaded candidate job (checked in launchd directly), or `paused`; run `recover` first. Triggers: pin on `origin/main` (read with `git show`, no checkout change) differs from the link target; `~/.local/ollama-<pin>/bin/ollama` exists and state records `evaluated: true` with a PR number; no `paused`; no other model resident. Steps: record `previous`; create the new link under a temporary name and rename it over the link; kickstart Ollama then orchestrator; verify within 10 minutes (version, recommended resident, `/health/ready` loaded, one-token completion); on failure repoint to `previous`, restart both, verify, write `paused`, request the attention issue. Holds `switch.lock` (phase `switching`) while switching; prunes old versions only after success, never the link target or the previous version. The attention issue is requested only through `env.notify`; `switcher.py` never imports the GitHub client. Task 25 binds `notify` to the GitHub path.

- [ ] **Step 1: RED.** `test_success`, `test_version_mismatch_after_restart_rolls_back`, `test_model_not_resident_rolls_back`, `test_health_failure_rolls_back_and_pauses`, `test_pin_version_not_installed_is_noop`, `test_installed_but_not_evaluated_is_noop`, `test_other_model_resident_is_noop`, `test_repeated_run_is_noop`, `test_link_never_absent_during_swap` (a watcher thread or a patched `os.replace` asserts the link resolves at every step), `test_interlock_weekly_lock_held`, `test_interlock_agents_stopped_flag`, `test_interlock_candidate_job_loaded_with_no_state_file`, `test_interlock_candidate_serving_with_link_on_old_version`, `test_run_refuses_to_start_while_switch_lock_live` (against Task 14), `test_interlock_paused` (an existing `paused` file: no link change, a log line), `test_enabled_false_stands_down`, `test_prune_keeps_exactly_target_previous_and_candidate_and_only_after_success` (after a failed switch nothing is pruned; the link target and `previous` are never removed).

- [ ] **Step 2 to 4:** RED, implement, GREEN. Gate G. Commit `feat(eval): autobump switcher and rollback (#53)`. Opus review.

### Task 24 (S): Weekly pipeline

Depends on 5, 8, 11, 15, 18, 20, 21.

**Files:** Create `autobump/weekly.py`, `tests/eval/autobump/test_weekly.py`.

**Interfaces:** Produces `run_weekly(*, env: AutobumpEnv, gh: GitHub, cfg: Config, dry_run: bool = False, force_version: str | None = None) -> WeeklyResult`. Sequence: recover; lock; token check; discover (`select_candidate` against the pin read from `origin/main`); install; window; evaluate guards (running `apply_candidate` in a clean worktree under the state dir to learn `rebuilt_recommended`); on a verified tree commit, push, open PR; poll for merge; increment `shadow_completed` once per run that opened a PR while `auto_merge` is false; mark `attempted`; record `installed[version].evaluated`. Failure rows of spec 10 map to issue comments through `pr_text`. Branching rule: a model missing after two suite failures, a deadline, or a failed offline verification opens no PR; any other guard trip opens a review PR. `shadow_completed` increments only for a run that reached guard evaluation and opened a PR (a quiet no-candidate exit or an aborted run does not count). Stand-down checks (`paused` file, `enabled: false`) come first, before the token read and before any agent stops. `dry_run` installs into a scratch directory with a stub `ollama` and evaluates guards against recorded reports, touching no agent and pushing nothing.

- [ ] **Step 1: RED.** `test_no_candidate_exits_quietly`, `test_download_failure_aborts_before_touching_agents`, `test_tripped_guard_opens_review_pr`, `test_double_suite_failure_opens_no_pr`, `test_deadline_opens_no_pr_and_comments`, `test_verification_failure_pushes_nothing`, `test_github_unreachable_stores_result_for_tend`, `test_dry_run_touches_no_agent_and_pushes_nothing`, `test_shadow_run_never_requests_merge`, `test_same_version_not_retried_without_force`, `test_paused_file_makes_weekly_stand_down_before_any_stop`, `test_enabled_false_makes_weekly_stand_down_before_any_stop`, `test_no_candidate_run_does_not_increment_shadow_completed`, `test_run_that_opened_a_pr_increments_shadow_completed_once`.
- [ ] **Step 2 to 4:** RED, implement, GREEN. Gate G. Commit `feat(eval): autobump weekly pipeline (#53)`.

### Task 25 (S): CLI and entry point

Depends on 24, 22, 23, 9, 17.

**Files:** Create `autobump/cli.py`, `tests/eval/autobump/test_cli.py`. Modify `server/orchestrator/pyproject.toml` (`[project.scripts]`: `sotto-autobump = "orchestrator.eval.autobump.cli:main"`).

**Interfaces:** Produces `main(argv: list[str] | None = None) -> int` with subcommands `run [--now] [--dry-run] [--version X --force]`, `tend`, `switch`, `recover`, `rollback`, `accept` (writes `anchor.json` from the PR branch baselines through `build_anchor`, commits to the branch), `set-token` (stdin only). Every network-capable subcommand reads the token first and exits before any agent stop on a token error.

- [ ] **Step 1: RED.** `test_parser_exposes_all_subcommands`, `test_set_token_reads_stdin_only`, `test_accept_writes_anchor_from_pr_baselines`, `test_run_dry_run_flag_reaches_pipeline`, `test_force_requires_version`.
- [ ] **Step 2 to 4:** RED, implement, GREEN. Check `uv run sotto-autobump --help` exits 0. Gate G. Commit `feat(eval): sotto-autobump command (#53)`.

### Task 26 (R): LaunchAgent templates and install wiring

Depends on 3 (command names are fixed by spec 1 and Task 25).

**Files:** Create `deploy/mac-mini/launchd/com.doyled-it.sotto.autobump-weekly.plist.template`, `...autobump-tend.plist.template`, `...autobump-switch.plist.template`. Modify `deploy/mac-mini/{install.sh,render.sh,sotto-mini.env.example}`, `server/orchestrator/tests/test_mac_mini_render.py`.

**Interfaces:** Weekly: `StartCalendarInterval` Weekday 0, 00:30. Tend: daily. Switch: 03:30 with one dict per Weekday 1 to 6 (never Sunday). All run `@AUTOBUMP_BIN@ <subcommand>`, log under `@SOTTO_HOME@/logs/`. New tokens `@AUTOBUMP_BIN@` and `@SOTTO_REPO@` are added to `render` (XML then sed escaping, in that order) and to `sotto-mini.env.example`. `install.sh` loads the autobump agents only when `SOTTO_AUTOBUMP=1` (Settled 1). `sotto-mini.env.example` sets `OLLAMA_BIN` to the link's `bin/ollama` (`$HOME/.local/ollama/bin/ollama` spelled with the example user placeholder), because the switch is a no-op unless the live agent launches through the link (Settled 3).

- [ ] **Step 1: RED.** `test_autobump_templates_parse_as_plists`, `test_switch_never_scheduled_on_sunday`, `test_weekly_is_sunday_0030`, `test_autobump_tokens_survive_sed_and_xml_specials`, `test_install_skips_autobump_agents_unless_enabled` (grep the script; no launchctl call in the test), `test_rendered_ollama_plist_invokes_the_link_path` (render the Ollama template with the env example's `OLLAMA_BIN` and assert `ProgramArguments[0]` is the link's `bin/ollama`, not a versioned or Homebrew path).
- [ ] **Step 2 to 4:** RED, implement, GREEN. Stamp new `.sh` and templates per the license-header tool where it applies. Gate G plus `bash -n deploy/mac-mini/install.sh`. Commit `feat(deploy): autobump LaunchAgents (#53)`. Opus review.

### Task 27 (M): Runbook

Depends on 25, 26.

**Files:** Modify `deploy/mac-mini/README.md`.

Content, no private paths or host names: what the three agents do; the dedicated clone is fetched and reset to `origin/main` each run, and its disk cost is stated next to the 5 GiB free-space check; `set-token` and the fine-grained token's exact permission table (spec 8) and 90 day lifetime; the `paused` file and how to clear it; the real archive's asset name and signature state, recorded once from the actual release before enabling (spec 3 step 5); the real `footprint` output sample; the noreply email check; manual `rollback`, `recover`, `run --now`, `--dry-run`; the first supervised switch followed by one manual `rollback` as the switch rehearsal (the command binds only the live link and launchctl would act on the real agents, so there is no scratch-link rehearsal); and last, the manual shadow-period enablement steps from spec 12 (enable the weekly agent with `auto_merge: false`, three completed runs, then a PR setting `auto_merge: true`, watch the first merge by hand). That last item is a note only. Nothing in this plan enables it.

- [ ] Write it, then a search for the em dash character in that file must find nothing. Commit `docs(deploy): autobump runbook (#53)`.

---

## Phase C: docs

### Task 28 (M): Component guides

Depends on 25, 27.

**Files:** Modify `server/orchestrator/src/orchestrator/eval/CLAUDE.md` (the "The Ollama pin" section: pin moves by autobump, the four guards and thresholds live in `config.json`, `anchor.json` advances only through `sotto-autobump accept`, `memory.json`, `pin_sites.json` and the generated published-state block, how to add a pin site), `deploy/CLAUDE.md` (the pin line: moves by autobump, switcher and `paused`, token held in the keychain, no workflow), root `CLAUDE.md` only if its pin sentence needs a pointer (keep manifest counts true). Replace, do not append; stay under 400 lines for component guides and 300 for the root.

- [ ] Edit, run `uv run pytest tests/eval/autobump/test_pin_sites.py tests/eval/autobump/test_published_state.py -x` (manifest counts still hold), then Gate G and the same em dash search on the three files. Commit `docs: autobump guides (#53)`.

---

## Spec section 13 coverage

| Spec 13 case | Task |
|---|---|
| Release selection table | 5 |
| Guard tables, boundaries, reason strings render | 6, 7, 8, 12 |
| Pin rewriting, allowlist, git grep, five focused tests, manifest covers hits | 4, 10, 11 |
| Release install cases | 15 |
| Window and recovery cases, lock cases | 14, 17, 18 |
| Switcher and interlock cases | 23 |
| GitHub: merge only on all guards and allowlist, trip does not merge, second run opens nothing, newer closes older, head gained commit, tend drops pending, expiry open/update/close, 401 and missing header fail closed, text scan | 19, 20, 21, 22, 12 |
| CI invariants (hosted runners, license headers, manifest, CLAUDE.md check) | Gate G in every task, 4, 28 |
| On the mini, once: dry run, shadow run, first supervised switch and one rollback | not testable in CI; runbook (27) and Task 24 `--dry-run` |

Cases from spec 13 that I could not place in a CI test: none, apart from the three on-mini rehearsals above. Spec 4's "refuses to run if suite settings differ" (not listed in 13) is placed in Tasks 3 and 18.

## Settled

All seven earlier open questions are settled with these answers.

1. `install.sh` loads the autobump agents only when `SOTTO_AUTOBUMP=1` is set in `sotto-mini.env` (Task 26).
2. The tool uses a dedicated clone under the autobump state directory, never the owner's working tree. It is fetched and reset to `origin/main` on each run so a drifted clone cannot produce a stale diff. Build commands run as subprocesses from that clone (`uv run python -m orchestrator.eval.comparison_build`). The suite runs from the installed orchestrator. The runbook states the clone's disk cost next to the 5 GiB check (Task 27). The `@SOTTO_REPO@` token is the clone's source remote only.
3. `OLLAMA_BIN` in the env example is the link's `bin/ollama`, with a render test (Task 26). The switcher never edits the plist.
4. Guard 4 stays pure: Task 11 runs `comparison_build` and passes `rebuilt_recommended` or `build_error` in `CandidateRun` (Task 8).
5. The PR allowlist is the spec 7 table plus `memory.json`, with manifest sites derived from `pin_sites.json`. The PR never edits `anchor.json`, `config.json` or `pin_sites.json` (Task 11).
6. `footprint` is parsed from a recorded sample with a `ps` RSS fallback that records the source. A real sample is captured on the mini before the shadow period (Tasks 16, 27).
7. v0.40.21 ships `ollama-darwin.tgz` with a sha256 digest. It stays one constant, `release.ASSET_NAME`, re-confirmed with `gh api` at build time (Task 5).
