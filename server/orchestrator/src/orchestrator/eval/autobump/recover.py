# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Crash recovery for the autobump window (#53, spec sections 4 and 11).

`recover` runs at login and before every run. It restores the live agent set when a run died
mid-window: the transient candidate job removed, the live Ollama agent running the link target,
the orchestrator and sidecar up, `/api/version` equal to the link target's version and the
recommended model resident.

Safety rules, in order of importance:

1. A lock that is not provably stale is never touched. Staleness is `lock.is_stale`, re-checked
   under the lock guard by `take_over_stale`.
2. The lock this module holds while restoring (phase `restoring`) is released only after the
   restore verified. On any failure it stays, `paused` is written and the attention issue is
   requested, so the next recovery retries once this process is gone.
3. The result is idempotent: with nothing flagged, nothing is stopped, started or written.
"""

from __future__ import annotations

import contextlib
from datetime import timedelta
from typing import Literal

from orchestrator.eval.autobump import lock
from orchestrator.eval.autobump.env import AutobumpEnv
from orchestrator.eval.autobump.state import State, StateCorruptError, set_paused

RecoverResult = Literal["nothing_to_do", "restored", "held", "failed"]

RESTORE_DEADLINE = timedelta(minutes=30)
VERIFY_TIMEOUT = timedelta(minutes=10)
POLL_SECONDS = 5.0
_LINK_PREFIX = "ollama-"


class RestoreError(Exception):
    """A restore step did not verify. The message carries no path and no output."""


def _link_version(env: AutobumpEnv) -> str:
    """Return the version the Ollama link points at (the directory name after `ollama-`).

    Arguments:
        env: The run environment.

    Returns:
        The version text after the `ollama-` prefix.

    Raises:
        RestoreError: If the link does not resolve or its target is not a versioned directory.
    """
    try:
        name = env.link_path.resolve(strict=True).name
    except OSError as exc:
        raise RestoreError("the Ollama link does not resolve") from exc
    if not name.startswith(_LINK_PREFIX) or len(name) == len(_LINK_PREFIX):
        raise RestoreError("the Ollama link target is not a versioned directory")
    return name[len(_LINK_PREFIX) :]


def _ensure_running(env: AutobumpEnv, label: str) -> None:
    """Restart a loaded agent, or load one the window had stopped.

    Arguments:
        env: The run environment.
        label: The agent label.

    Raises:
        RestoreError: If the agent is not loaded afterwards.
    """
    if env.launchctl.is_loaded(label):
        env.launchctl.kickstart(label)
    else:
        env.launchctl.start(label)
    if not env.launchctl.is_loaded(label):
        raise RestoreError("an agent did not load")


def _verify(env: AutobumpEnv, version: str, model: str) -> None:
    """Wait for the engine to report the link version and hold the recommended model.

    Arguments:
        env: The run environment.
        version: The version the engine must report.
        model: The model tag that must be resident.

    Raises:
        RestoreError: If both are not true within `VERIFY_TIMEOUT`.
    """
    deadline = env.clock.now() + VERIFY_TIMEOUT
    while True:
        try:
            ok = env.ollama.version() == version and model in env.ollama.resident_models()
        except Exception:  # the engine is still starting; the deadline bounds the wait
            ok = False
        if ok:
            return
        if env.clock.now() >= deadline:
            raise RestoreError("the engine did not verify")
        env.clock.sleep(POLL_SECONDS)


def _restore(env: AutobumpEnv) -> None:
    """Put the live set back and verify it. Raises on the first step that fails.

    Arguments:
        env: The run environment.

    Raises:
        RestoreError: If a step does not verify. Launchctl errors propagate as `RuntimeError`.
    """
    version = _link_version(env)
    if env.launchctl.is_loaded(env.candidate_label):
        env.launchctl.remove(env.candidate_label)
        if env.launchctl.is_loaded(env.candidate_label):
            raise RestoreError("the candidate job is still loaded")
    # Reload (not kickstart) so launchd starts the binary the link points at now.
    if env.launchctl.is_loaded(env.ollama_label):
        env.launchctl.stop(env.ollama_label)
    env.launchctl.start(env.ollama_label)
    if not env.launchctl.is_loaded(env.ollama_label):
        raise RestoreError("the Ollama agent did not load")
    # The orchestrator loads the model at startup, so verify after it is up.
    _ensure_running(env, env.orchestrator_label)
    _ensure_running(env, env.sidecar_label)
    _verify(env, version, env.recommended_model())


# Public name for the restore, used by the measurement window: every step verifies or raises.
restore_live_set = _restore


def _fail(env: AutobumpEnv) -> RecoverResult:
    """Pause, then request the attention issue. A failing notification never undoes the pause.

    Arguments:
        env: The run environment.

    Returns:
        `failed`.
    """
    set_paused(env.state_dir, "restore_failed")
    with contextlib.suppress(Exception):
        env.notify("restore_failed")
    return "failed"


def recover(*, env: AutobumpEnv) -> RecoverResult:
    """Restore the live agent set after a crashed run.

    Arguments:
        env: The run environment.

    Returns:
        `nothing_to_do` when the lock is absent and nothing needs repair. `held` when a live
        (or unreadable, or young corrupt) lock exists or another process took the lock first;
        nothing is touched. `restored` when the live set was restored and verified, the lock
        released and the agents-stopped flag cleared. `failed` when a restore step failed: the
        lock stays, `paused` is written (`restore_failed`) and `notify` is called.
    """
    now = env.clock.now()
    try:
        info = lock.read(env.lock_path)
        stale = info is not None and lock.is_stale(info, now=now, proc=env.proc)
    except lock.LockError:
        return "held"
    if info is not None and not stale:
        return "held"

    state_ok = True
    try:
        state = env.state.load()
    except StateCorruptError:
        state, state_ok = State(agents_stopped=True), False  # restore is safe to repeat
    flagged = state.agents_stopped or env.launchctl.is_loaded(env.candidate_label)
    if info is None and not flagged:
        return "nothing_to_do"

    try:
        if info is not None and not lock.take_over_stale(env.lock_path, now=now, proc=env.proc):
            return "held"
        handle = lock.acquire(
            env.lock_path, phase="restoring", deadline=now + RESTORE_DEADLINE, proc=env.proc
        )
    except (lock.LockHeld, lock.LockError):
        return "held"

    try:
        _restore(env)
        if state_ok and state.agents_stopped:
            state.agents_stopped = False
            env.state.save(state)
    except Exception:  # any failure keeps the lock and pauses; the next recovery retries
        return _fail(env)
    handle.release()
    return "restored"
