# How the autonomous engine flows, and where you come in

Two loops: a fully autonomous per-issue loop that runs without you, and a
per-milestone boundary that is your checkpoint. See `playbook.md` for the exact
per-issue procedure and `README.md` for the control surface.

```
        ┌─────────────────────────  AUTONOMOUS (every 2h, no you)  ──────────────────────────┐
        │                                                                                     │
        ▼                                                                                     │
   launchd fires                                                                              │
        │                                                                                     │
        ▼                                                                                     │
   run_engine.sh ──► read STATE.json ──[paused?]──► yes ──► do nothing, wait for next firing  │
        │                              │                                                      │
        │                              no                                                     │
        ▼                              ▼                                                      │
   next_issue.py picks the next  status:ready  issue (deps met, not needs-human)              │
        │                                                                                     │
        ▼                                                                                     │
   headless Claude (creative):  claim → branch → TDD → self-review → commit → handoff file    │
        │                                                                                     │
        ▼                                                                                     │
   run_engine.sh (bash):  git push → open PR → wait CI ─[green?]─► merge into milestone/phase-N│
        │                                            │                                        │
        │                                            no ──► leave PR open, stop  ◄── you (rare)│
        ▼                                                                                     │
   relabel issue status:done → append Decision Log → unblock dependents ──────────────────┘
        │
        │   ...repeats issue by issue until the phase's ready+blocked queue is empty...
        ▼
  ┌──────────────────────────────────────────────────────────────────────────────────┐
  │  PHASE DRAINED  ->  engine stacks milestone/phase-(N+1) off phase-N and keeps going │
  └──────────────────────────────────────────────────────────────────────────────────┘
        │
        ▼
   YOU (whenever, non-blocking):  review a completed phase's stacked branch
         ->  open + merge its  milestone/phase-N -> main  PR  (the stack promotes in order)
```

## When you get involved

**Reviewing completed phases, on your own schedule (non-blocking).**

- The engine self-merges each issue into its integration branch
  (`milestone/phase-N`), never into `main`. A whole phase accumulates there,
  untouched by you.
- When a phase has no ready work left, the engine does NOT stop: it stacks
  `milestone/phase-(N+1)` off the current phase branch (so the next phase carries
  all prior phases' code and finalized specs) and keeps building. The phases pile
  up as a stack of `milestone/phase-N` branches.
- You review each completed phase as one diff and promote it to `main` with a
  `milestone/phase-N -> main` PR whenever you like, oldest phase first. That review
  no longer blocks the engine from making progress on later phases.

Three smaller, non-blocking touchpoints in between, whenever you feel like it:

1. **`needs-human` issues** (model tags, the Mac mini, Apple signing cert, Shizuku,
   the relay-exception and tool-audit-retention decisions). The engine skips these
   and keeps going; they wait for you. Knock them out anytime.
2. **Decision Log (a pinned issue titled "Decision Log").** The engine appends `REVIEW`-flagged calls as it
   works. Glance at it whenever; nothing blocks on it.
3. **A CI-red PR** (rare). The engine never merges a red PR; it leaves it open and
   moves on, so it shows up in `gh pr list` and you can nudge it.

So day to day you do nothing. Per phase you review one PR and merge it to main
whenever you like; the engine advances to the next phase on its own. Everything
else is the loop above.

## The controls, in one place

- Pause: set `paused: true` in `STATE.json`, or `launchctl bootout gui/$(id -u)/com.sotto.engine`.
- Advance a phase: automatic. The engine treats `active_milestone` as a floor and falls through to later phases when the current one has no ready work. Set it only to raise the floor (skip ahead) or pin the engine to one phase.
- Watch: `gh pr list --repo hey-sotto/sotto`, `tail -f automation/.engine-logs/run-*.log`, the Decision Log issue.
