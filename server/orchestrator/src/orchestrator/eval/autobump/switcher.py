# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""The engine switch and its rollback (#53, spec section 11).

`switch` moves the Ollama link to the version the pin on `origin/main` names, when that version
was installed and measured by an autobump run, then restarts the engine and the orchestrator and
verifies the result. Any failure repoints the link to the previous version, restarts both and
verifies again, then writes `paused` and requests the attention issue through `env.notify`. This
module never imports the GitHub client.

Safety rules, in order of importance:

1. The link never goes missing. A new symlink is created under a temporary name in the link's
   directory and renamed over the link (`os.replace`, atomic), so the link resolves at every step.
2. Every interlock is checked before anything changes: the kill switch in the config, the
   `paused` file, a live weekly lock, the agents-stopped flag, a loaded candidate job (asked of
   launchd directly), a different engine version serving than the link names, another model
   resident. `recover` runs first, so a crashed window is repaired before a switch is considered.
3. `switch.lock` (phase `switching`, left `finishing` when a settlement could not write its
   pause) is held for the whole switch. The weekly run (Sunday) and the switcher (Monday to
   Saturday) run on disjoint days. `window.py` and `recover.py` do not read `switch.lock`; the
   weekly run's own refusal against a live `switch.lock` is Task 24, not this module. A weekly
   lock that appears after the switch lock is taken makes the switch stand down.
4. Old versions are pruned only after a verified success, and the link target, the previous
   version and the newest candidate are never removed.
5. Verification needs a `Probe` (the orchestrator's `/health/ready` and a one-token completion).
   With no probe a switch or rollback stands down rather than run unverified.
6. A dead owner's `switch.lock` (phase `switching`) means a crashed switch. It is taken over and
   settled first: the link version is verified (agents restarted) and confirmed, or rolled back
   to the recorded previous version, before any trigger is evaluated. A `finishing` lock (see
   rule 8) is taken over and re-verified instead. A run stopped by `paused` or `enabled: false`
   leaves the crashed lock untouched, so an unverified engine keeps running until the operator
   clears the pause (or re-enables) and a later run settles it.
7. The in-flight record `switch_op` is cleared on every terminal path of a run that holds the
   lock with no crash to settle (and at its start, in case an earlier clear failed). An
   unexpected exception in such a run keeps the record and the lock (`switching`) instead, so the
   next run heals it as a crash rather than leaving the engine with no evidence that anything ran.
8. When a settlement cannot write the pause the lock is kept as `finishing`. A later run takes it
   over and re-verifies the current link as it stands (one cheap check, no restart): healthy, it
   stands down and releases the lock; not healthy, it retries the pause and the notice and keeps
   the lock `finishing`, so an engine left in service is re-examined every run rather than
   forgotten. Once the pause is written the unverified engine stays in service unmonitored only
   until the operator clears the pause. A crash settlement that did write the pause
   (`settle_error`) keeps the `switching` phase and settles again after the pause is cleared.

Nothing logged or notified carries a path, a command output or a token: only typed reason codes.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Literal, Protocol

from orchestrator.eval.autobump import lock
from orchestrator.eval.autobump.config import Config
from orchestrator.eval.autobump.env import AutobumpEnv, Clock
from orchestrator.eval.autobump.pinsites import COMPARISON_PATH
from orchestrator.eval.autobump.recover import recover
from orchestrator.eval.autobump.runner import Runner
from orchestrator.eval.autobump.state import PauseReason, paused, set_paused

log = logging.getLogger(__name__)

Outcome = Literal["switched", "noop", "rolled_back", "failed"]

# Every fixed code a `SwitchResult.reason` can carry. A `Literal` so a typo is a type error
# rather than a silent miscompare; the codes compared in control flow also have named constants.
Reason = Literal[
    "disabled",
    "paused",
    "weekly_lock",
    "recover_held",
    "recover_failed",
    "recovered",
    "state_unreadable",
    "agents_stopped",
    "candidate_loaded",
    "no_probe",
    "switch_lock",
    "pin_unreadable",
    "link_unresolved",
    "up_to_date",
    "engine_unreachable",
    "candidate_serving",
    "not_installed",
    "not_evaluated",
    "other_model_resident",
    "no_previous",
    "previous_missing",
    "crashed_switch_confirmed",
    "finishing_confirmed",
    "crashed_switch",
    "crashed_rollback",
    "verify_failed",
    "swap_error",
    "rollback_failed",
    "switch_failed",
    "state_error",
    "settle_error",
    "settle_error_unpaused",
]

SWITCH_LOCK = "switch.lock"
PREVIOUS_KEY = "previous_engine"
VERIFY_TIMEOUT = timedelta(minutes=10)
# Must exceed the longest a switch can legitimately take (two 10 minute verifications plus
# launchctl waits and a settlement), or a live owner would read as a crashed one.
LOCK_DEADLINE = timedelta(hours=2)
OP_KEY = "switch_op"
# Marks that a `finishing` settlement already requested the attention issue, so a run that cannot
# write the pause does not re-notify every time (best effort: it rides the same state the pause
# would, so a truly unwritable state directory simply notifies again, which is acceptable).
SETTLE_NOTIFIED_KEY = "settle_notified"
WEEKLY_LOCK: Reason = "weekly_lock"
SETTLE_ERROR: Reason = "settle_error"
SETTLE_UNPAUSED: Reason = "settle_error_unpaused"
FINISHING_CONFIRMED: Reason = "finishing_confirmed"
POLL_SECONDS = 5.0
_PREFIX = "ollama-"
_VERSION = re.compile(r"\d+(?:\.\d+)+")


@dataclass(frozen=True)
class SwitchResult:
    """How a switch or rollback ended.

    Arguments:
        outcome: `switched`, `noop` (nothing changed), `rolled_back` (the previous version is
            serving again) or `failed` (the rollback itself did not verify, or the link could
            not be changed).
        reason: A fixed code for a `noop`, `rolled_back` or `failed` outcome, else None.
        version: The version now live when the outcome is `switched` or `rolled_back`.
    """

    outcome: Outcome
    reason: Reason | None = None
    version: str | None = None


class Probe(Protocol):
    """Checks that go through the orchestrator, injected so tests never need one."""

    def health_loaded(self, model: str) -> bool:
        """Report whether `/health/ready` shows the model `loaded`."""
        ...

    def complete_one_token(self, model: str) -> bool:
        """Report whether a one-token completion through the orchestrator's own route works."""
        ...


class _Failure(Exception):
    """A switch step failed. Carries no detail, so nothing sensitive can leak."""


def _noop(reason: Reason) -> SwitchResult:
    log.info("autobump switch stands down: %s", reason)
    return SwitchResult("noop", reason)


def read_pin_from_origin(run: Runner, repo_path: Path) -> str:
    """Read the engine pin from `origin/main` without touching the checkout.

    Arguments:
        run: The command runner (only `git show` is run).
        repo_path: The dedicated clone.

    Returns:
        The `pinned_engine` of the comparison data on `origin/main`.

    Raises:
        ValueError: If git fails, the output is not JSON, or the pin is not a plain version.
    """
    result = run(["git", "show", f"origin/main:{COMPARISON_PATH}"], cwd=repo_path)
    if result.returncode != 0:
        raise ValueError("could not read the pin from origin/main")
    try:
        pin = json.loads(result.output)["pinned_engine"]
    except (ValueError, KeyError, TypeError) as exc:
        raise ValueError("the comparison data has no readable pin") from exc
    if not isinstance(pin, str) or not _VERSION.fullmatch(pin):
        raise ValueError("the pin is not a plain version")
    return pin


def _link_version(env: AutobumpEnv) -> str:
    """Return the version the link points at, or raise `_Failure`."""
    try:
        name = env.link_path.resolve(strict=True).name
    except OSError as exc:
        raise _Failure("link does not resolve") from exc
    version = name.removeprefix(_PREFIX)
    if not name.startswith(_PREFIX) or not _VERSION.fullmatch(version):
        raise _Failure("link target is not a versioned directory")
    return version


def _version_dir(env: AutobumpEnv, version: str) -> Path:
    return env.link_path.parent / f"{_PREFIX}{version}"


def _temp_link(env: AutobumpEnv) -> Path:
    return env.link_path.parent / f".{env.link_path.name}.switch-tmp"


def _clear_temp(tmp: Path) -> None:
    """Remove whatever a crash left at the temporary link name (a symlink, a file or a directory).

    Raises:
        _Failure: If it cannot be removed, so the caller reports a typed failure.
    """
    try:
        if tmp.is_symlink() or tmp.is_file():
            tmp.unlink()
        elif tmp.exists():
            shutil.rmtree(tmp)
    except OSError as exc:
        raise _Failure("stale swap temp cannot be removed") from exc


def _point_link(env: AutobumpEnv, version: str) -> None:
    """Repoint the link atomically: new symlink under a temporary name, renamed over the link."""
    link = env.link_path
    tmp = _temp_link(env)
    _clear_temp(tmp)
    os.symlink(_version_dir(env, version), tmp)
    try:
        os.replace(tmp, link)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise


def _restart(env: AutobumpEnv) -> None:
    """Restart Ollama, then the orchestrator (which loads the model at startup)."""
    env.launchctl.kickstart(env.ollama_label)
    env.launchctl.kickstart(env.orchestrator_label)


def _verify(
    env: AutobumpEnv, clock: Clock, version: str, probe: Probe, *, wait: bool = True
) -> bool:
    """Wait up to `VERIFY_TIMEOUT` for the engine to pass every check.

    Arguments:
        env: The run environment.
        clock: Time for the deadline and the waits.
        version: The version `/api/version` must report.
        probe: The orchestrator checks.
        wait: False makes one check and returns at once.

    Returns:
        True when the version matches, the recommended model is resident and, with a probe,
        `/health/ready` shows it loaded and a one-token completion works.
    """
    model = env.recommended_model()
    deadline = clock.now() + VERIFY_TIMEOUT
    while True:
        try:
            ok = env.ollama.version() == version and model in env.ollama.resident_models()
            if ok:
                ok = probe.health_loaded(model) and probe.complete_one_token(model)
        except Exception:  # the engine or orchestrator is still starting; the deadline bounds it
            ok = False
        if ok:
            return True
        if not wait or clock.now() >= deadline:
            return False
        clock.sleep(POLL_SECONDS)


def _notify(env: AutobumpEnv, reason: PauseReason) -> None:
    """Request the attention issue. A failing notification never undoes the pause."""
    with contextlib.suppress(Exception):
        env.notify(reason)


def _roll_back(
    env: AutobumpEnv, clock: Clock, previous: str, probe: Probe, *, cause: Reason
) -> SwitchResult:
    """Repoint to `previous`, restart both agents and verify, then pause and notify.

    Arguments:
        env: The run environment.
        clock: Time for the verification.
        previous: The version to return to.
        probe: The orchestrator checks.
        cause: A fixed code logged for the operator.

    Returns:
        `rolled_back` when the previous version verified, else `failed`.
    """
    log.warning("autobump switch rolls back: %s", cause)
    try:
        try:
            _record_op(env, "rolling_back", previous, _link_version(env))
        except Exception:  # the rollback matters more than its record
            log.warning("autobump could not record the rollback")
        _point_link(env, previous)
        _restart(env)
        verified = _verify(env, clock, previous, probe)
    except Exception:
        verified = False
    if verified:
        set_paused(env.state_dir, "switch_failed")
        _notify(env, "switch_failed")
        _clear_op(env)
        return SwitchResult("rolled_back", cause, previous)
    set_paused(env.state_dir, "rollback_failed")
    _notify(env, "rollback_failed")
    _clear_op(env)
    return SwitchResult("failed", "rollback_failed", previous)


def _switch_lock_path(env: AutobumpEnv) -> Path:
    return env.lock_path.parent / SWITCH_LOCK


def _weekly_lock_live(env: AutobumpEnv) -> bool:
    """Report whether a weekly lock exists that is not provably stale (unreadable counts live)."""
    try:
        info = lock.read(env.lock_path)
        return info is not None and not lock.is_stale(info, now=env.clock.now(), proc=env.proc)
    except lock.LockError:
        return True


def _take_switch_lock(env: AutobumpEnv, clock: Clock) -> tuple[lock.LockHandle, str | None] | None:
    """Create `switch.lock`, taking over a stale one.

    Returns:
        The handle and the phase of the dead owner's lock when one was taken over: `switching`
        for a crashed switch, `finishing` for a settlement that could not write its pause, else
        None for a clean acquire. None (the whole result) when a live lock is held.
    """
    path = _switch_lock_path(env)
    deadline = clock.now() + LOCK_DEADLINE
    took_over: str | None = None
    for _ in range(2):
        try:
            return lock.acquire(
                path, phase="switching", deadline=deadline, proc=env.proc
            ), took_over
        except lock.LockHeld:
            try:
                info = lock.read(path)
                if (
                    info is not None
                    and not info.corrupt
                    and info.phase in ("switching", "finishing")
                ):
                    took_over = info.phase
                else:
                    took_over = None
                if not lock.take_over_stale(path, now=clock.now(), proc=env.proc):
                    return None
            except lock.LockError:
                return None
    return None


def _settle_failed(env: AutobumpEnv, version: str | None) -> SwitchResult:
    set_paused(env.state_dir, "rollback_failed")
    _notify(env, "rollback_failed")
    _clear_op(env)
    return SwitchResult("failed", "rollback_failed", version)


def _verified_after_restart(env: AutobumpEnv, clock: Clock, version: str, probe: Probe) -> bool:
    try:
        _restart(env)
        return _verify(env, clock, version, probe)
    except Exception:
        return False


def _verified_as_is_then_restart(
    env: AutobumpEnv, clock: Clock, version: str, probe: Probe
) -> bool:
    """Verify the engine as it stands; restart both agents only when it is not healthy."""
    if _verify(env, clock, version, probe, wait=False):
        return True
    return _verified_after_restart(env, clock, version, probe)


def _end_settlement(
    handle: lock.LockHandle, result: SwitchResult, *, took_over: str | None
) -> None:
    """Release the lock when settled. Keep it, as evidence, when settlement itself broke.

    A `finishing` takeover that confirmed the engine releases the lock; one that did not keeps it
    `finishing`, whether or not the pause was written, so a later run re-verifies. A crash
    settlement with the pause written (`settle_error`) keeps `switching` so a later run settles
    again; with no pause written (`settle_error_unpaused`) the phase becomes `finishing`.

    Arguments:
        handle: The lock this run holds.
        result: How the run ended.
        took_over: The phase of the lock this run took over (`switching`, `finishing`) or None
            for a clean acquire.
    """
    if took_over == "finishing":
        if result.reason == FINISHING_CONFIRMED:
            handle.release()
        else:
            with contextlib.suppress(Exception):
                handle.set_phase("finishing")
        return
    if result.reason == SETTLE_ERROR:
        return
    if result.reason == SETTLE_UNPAUSED:
        with contextlib.suppress(Exception):
            handle.set_phase("finishing")
        return
    handle.release()


def _finish_run(
    env: AutobumpEnv, handle: lock.LockHandle, result: SwitchResult | None, took_over: str | None
) -> None:
    """Dispose of the lock when a run that held it ends.

    An exception propagating (`result is None`) keeps the lock and the in-flight record as crash
    evidence only when the link may have moved: a crash lock was taken over, or a record exists
    (it is written right before the first link change). An exception before that releases the
    lock cleanly, so the next run does not heal a crash that never happened. A weekly-lock recheck
    that lost a race keeps a taken-over lock for the next run. Otherwise `_end_settlement` decides.

    Arguments:
        env: The run environment (to look for an in-flight record).
        handle: The lock this run holds.
        result: How the run ended, or None when an exception is propagating out of it.
        took_over: The phase of a lock this run took over, or None for a clean acquire.
    """
    if result is None:
        if took_over == "switching" or _op_record_present(env):
            return
        handle.release()
        return
    if took_over is not None and result.reason == WEEKLY_LOCK:
        return
    _end_settlement(handle, result, took_over=took_over)


def _settle_finishing(env: AutobumpEnv, clock: Clock, probe: Probe) -> SwitchResult:
    """Re-examine an engine left behind by a settlement that could not write its pause.

    The lock was kept as `finishing`. Verify the current link as it stands (one cheap check, no
    restart). Healthy: drop the in-flight record and stand down, so the lock is released. Not
    healthy: retry the pause and the notice, so the engine does not stay in service unmonitored
    and forgotten, and keep the lock `finishing` for the next run.

    A single failing check does not pause: the engine may be mid-reload, so one short wait and a
    retry run before it is judged unhealthy. While the pause stays unwritable the notice is sent
    once (a marker in state), not every run.

    Arguments:
        env: The run environment.
        clock: Time for the verification.
        probe: The orchestrator checks.

    Returns:
        A `noop` with reason `finishing_confirmed` when healthy; else a `failed` result whose
        reason is `settle_error` (pause written) or `settle_error_unpaused` (pause still not
        writable), both of which keep the lock `finishing`.
    """
    try:
        current = _link_version(env)
        healthy = _verify(env, clock, current, probe, wait=False)
        if not healthy:
            clock.sleep(POLL_SECONDS)  # the engine may be mid-reload: one retry before pausing
            healthy = _verify(env, clock, current, probe, wait=False)
    except Exception:  # an unresolved link or an engine still down: treat as not healthy
        healthy = False
    if healthy:
        _clear_settle_notified(env)
        _clear_op(env)
        return _noop(FINISHING_CONFIRMED)
    pause_written = True
    try:
        set_paused(env.state_dir, "rollback_failed")
    except Exception:
        pause_written = _is_paused(env)
    if pause_written:
        # The engine is now monitored through `paused`; the interlock stops later runs, so this
        # notice fires at most once. Clear the marker for any later finishing episode.
        _notify(env, "rollback_failed")
        _clear_settle_notified(env)
        return SwitchResult("failed", SETTLE_ERROR)
    if not _settle_notified(env):
        _notify(env, "rollback_failed")
        _set_settle_notified(env)
    return SwitchResult("failed", SETTLE_UNPAUSED)


def _heal_crashed_switch(env: AutobumpEnv, clock: Clock, probe: Probe) -> SwitchResult:
    """Settle a switch whose owner died. Never raises and never releases anything.

    A caller keeps `switch.lock` when the result reason is `settle_error`, so the next run still
    sees the crash. Any exception here pauses (best effort) and reports `settle_error`.

    Arguments:
        env: The run environment.
        clock: Time for the verification.
        probe: The orchestrator checks.

    Returns:
        See `_settle`; `failed` with reason `settle_error` when settlement itself broke.
    """
    try:
        return _settle(env, clock, probe)
    except Exception:
        log.error("autobump could not settle a crashed switch")
        pause_written = True
        try:
            set_paused(env.state_dir, "rollback_failed")
        except Exception:
            pause_written = _is_paused(env)
        with contextlib.suppress(Exception):
            _notify(env, "rollback_failed")
        if not pause_written:
            # The kept lock becomes `finishing`; mark it notified so `_settle_finishing` does not
            # re-notify every run while the pause stays unwritable.
            _set_settle_notified(env)
        return SwitchResult("failed", SETTLE_ERROR if pause_written else SETTLE_UNPAUSED)


def _settle(env: AutobumpEnv, clock: Clock, probe: Probe) -> SwitchResult:
    """Decide from the in-flight record what the crashed owner was doing, and finish it.

    - `switch`, link on the new version: restart both agents and verify it. Confirmed, or rolled
      back to the recorded `from` version (paused `switch_failed`).
    - `switch`, link on `from`: the swap never happened. Verify as it stands.
    - `rolling_back`: the failed switch was being undone. Put the link on `from`, restart,
      verify, pause `switch_failed`.
    - `rollback` (manual): the link is on `from` (nothing happened) or `to` (verify, pause
      `manual`).
    - No record: nothing is known to have changed, so verify as it stands (no rollback).
    """
    log.warning("autobump found a crashed switch")
    _clear_temp(_temp_link(env))
    current = _link_version(env)
    record = _load_op(env)
    if record is None:
        if _verified_as_is_then_restart(env, clock, current, probe):
            _clear_op(env)  # also drops a malformed record
            return _noop("crashed_switch_confirmed")
        return _settle_failed(env, current)

    frm, to, op = record["from"], record["to"], record["op"]
    frm_ok = (_version_dir(env, frm) / "bin" / "ollama").is_file()
    if op == "switch":
        if current != to:
            if _verified_as_is_then_restart(env, clock, current, probe):
                _clear_op(env)
                return _noop("crashed_switch_confirmed")
            return _settle_failed(env, current)
        if _verified_after_restart(env, clock, to, probe):
            _clear_op(env)
            return _noop("crashed_switch_confirmed")
        if frm_ok:
            return _roll_back(env, clock, frm, probe, cause="crashed_switch")
        return _settle_failed(env, current)
    if op == "rolling_back":
        if frm_ok:
            return _roll_back(env, clock, frm, probe, cause="crashed_rollback")
        return _settle_failed(env, current)
    # a manual rollback
    if current != to:
        _clear_op(env)
        return _noop("crashed_switch_confirmed")
    if not _verified_as_is_then_restart(env, clock, to, probe):
        return _settle_failed(env, to)
    state = env.state.load()
    state.extra[PREVIOUS_KEY] = frm
    state.extra.pop(OP_KEY, None)
    env.state.save(state)
    set_paused(env.state_dir, "manual")
    return SwitchResult("rolled_back", None, to)


def _prune(env: AutobumpEnv, target: str, previous: str) -> None:
    """Remove version directories except the link target, the previous version and the candidate.

    The candidate is the newest installed version above the target. Directories whose names are
    not a plain version (staging directories) are left alone, and so is anything that is a
    symlink. Failures are ignored: pruning only saves disk.
    """
    base = env.link_path.parent
    found: dict[str, Path] = {}
    for entry in base.glob(f"{_PREFIX}*"):
        version = entry.name.removeprefix(_PREFIX)
        if _VERSION.fullmatch(version) and entry.is_dir() and not entry.is_symlink():
            found[version] = entry

    def key(version: str) -> tuple[int, ...]:
        return tuple(int(part) for part in version.split("."))

    keep = {target, previous}
    newer = [v for v in found if key(v) > key(target)]
    if newer:
        keep.add(max(newer, key=key))
    for version, path in found.items():
        if version not in keep:
            shutil.rmtree(path, ignore_errors=True)


def _load_op(env: AutobumpEnv) -> dict[str, str] | None:
    """Return the in-flight operation record (`op`, `from`, `to`), or None when there is none."""
    raw = env.state.load().extra.get(OP_KEY)
    if not isinstance(raw, dict):
        return None
    op, frm, to = raw.get("op"), raw.get("from"), raw.get("to")
    ok = op in ("switch", "rolling_back", "rollback")
    if not (ok and all(isinstance(v, str) and _VERSION.fullmatch(v) for v in (frm, to))):
        return None
    return {"op": str(op), "from": str(frm), "to": str(to)}


def _record_op(
    env: AutobumpEnv, op: str, frm: str, to: str, *, previous: str | None = None
) -> None:
    """Persist the in-flight record, and the previous version with it, in one save.

    Called before the first link change of each step, so a crash after it always finds the
    record, and one before it finds no record (it is cleared when an operation settles).
    """
    state = env.state.load()
    state.extra[OP_KEY] = {"op": op, "from": frm, "to": to}
    if previous is not None:
        state.extra[PREVIOUS_KEY] = previous
    env.state.save(state)


def _clear_op(env: AutobumpEnv) -> None:
    """Drop the in-flight record once the operation is settled. Best effort."""
    with contextlib.suppress(Exception):
        state = env.state.load()
        if state.extra.pop(OP_KEY, None) is not None:
            env.state.save(state)


def _op_record_present(env: AutobumpEnv) -> bool:
    """Report whether an in-flight record is on disk (so the link may have moved).

    Reading the state can itself fail; then this fails closed (True) so the lock is kept as
    evidence rather than released over an unknown state.
    """
    try:
        return isinstance(env.state.load().extra.get(OP_KEY), dict)
    except Exception:
        return True


def _is_paused(env: AutobumpEnv) -> bool:
    """Report `paused`, treating a read error as not paused (never raises)."""
    try:
        return paused(env.state_dir)
    except Exception:
        return False


def _settle_notified(env: AutobumpEnv) -> bool:
    """Report whether a finishing settlement already requested the attention issue.

    A read error reports False, so an alert is never suppressed by an unreadable state.
    """
    try:
        return bool(env.state.load().extra.get(SETTLE_NOTIFIED_KEY))
    except Exception:
        return False


def _set_settle_notified(env: AutobumpEnv) -> None:
    """Record that the finishing settlement notified. Best effort."""
    with contextlib.suppress(Exception):
        state = env.state.load()
        state.extra[SETTLE_NOTIFIED_KEY] = True
        env.state.save(state)


def _clear_settle_notified(env: AutobumpEnv) -> None:
    """Drop the notified marker once the finishing settlement resolves. Best effort."""
    with contextlib.suppress(Exception):
        state = env.state.load()
        if state.extra.pop(SETTLE_NOTIFIED_KEY, None) is not None:
            env.state.save(state)


def _interlock(env: AutobumpEnv, cfg: Config) -> SwitchResult | None:
    """Run the stand-down checks. Returns the no-op result, or None when the switch may go on."""
    if not cfg.enabled:
        return _noop("disabled")
    if paused(env.state_dir):
        return _noop("paused")
    if _weekly_lock_live(env):
        return _noop("weekly_lock")
    outcome = recover(env=env)
    if outcome == "held":
        return _noop("recover_held")
    if outcome == "failed":
        return _noop("recover_failed")
    if outcome == "restored":
        return _noop("recovered")
    try:
        state = env.state.load()
    except Exception:
        return _noop("state_unreadable")
    if state.agents_stopped:
        return _noop("agents_stopped")
    if env.launchctl.is_loaded(env.candidate_label):
        return _noop("candidate_loaded")
    return None


def switch(
    *,
    env: AutobumpEnv,
    cfg: Config,
    pin_reader: Callable[[], str],
    clock: Clock | None = None,
    probe: Probe | None = None,
) -> SwitchResult:
    """Switch the engine link to the pinned version when every condition holds.

    Arguments:
        env: The run environment.
        cfg: The autobump config (`enabled` is the kill switch).
        pin_reader: Returns the pin on `origin/main` (see `read_pin_from_origin`).
        clock: Time for the lock deadline and verification; defaults to `env.clock`.
        probe: The orchestrator health and completion checks. Without one nothing is switched.

    Returns:
        The result. A `noop` changes nothing. `switched` means the new engine verified.
        `rolled_back` means the previous engine is serving again and `paused` is written.
        `failed` means the rollback did not verify (paused as `rollback_failed`), the link
        could not be changed, or settling a crashed switch broke (`settle_error`, or
        `settle_error_unpaused` when no pause could be written).
    """
    clock = clock or env.clock
    if probe is None:
        return _noop("no_probe")
    stand_down = _interlock(env, cfg)
    if stand_down is not None:
        return stand_down

    taken = _take_switch_lock(env, clock)
    if taken is None:
        return _noop("switch_lock")
    handle, took_over = taken
    result: SwitchResult | None = None
    try:
        if _weekly_lock_live(env):  # a run began between the first check and our lock
            result = _noop(WEEKLY_LOCK)
            return result
        if took_over == "switching":
            result = _heal_crashed_switch(env, clock, probe)
            return result
        if took_over == "finishing":
            result = _settle_finishing(env, clock, probe)
            return result
        result = _decide_and_switch(env, clock, pin_reader, probe)
        return result
    finally:
        _finish_run(env, handle, result, took_over)


def _decide_and_switch(
    env: AutobumpEnv, clock: Clock, pin_reader: Callable[[], str], probe: Probe
) -> SwitchResult:
    """Evaluate the triggers and switch when they all hold. Holds `switch.lock` already."""
    _clear_op(env)  # nothing is in flight, so any record is left over from an unclean exit
    try:
        pin = pin_reader()
    except Exception:
        return _noop("pin_unreadable")
    if not isinstance(pin, str) or not _VERSION.fullmatch(pin):
        return _noop("pin_unreadable")
    try:
        current = _link_version(env)
    except _Failure:
        return _noop("link_unresolved")
    if pin == current:
        return _noop("up_to_date")
    try:
        serving = env.ollama.version()
        resident = env.ollama.resident_models()
    except Exception:
        return _noop("engine_unreachable")
    if serving != current:
        return _noop("candidate_serving")
    if not (_version_dir(env, pin) / "bin" / "ollama").is_file():
        return _noop("not_installed")
    try:
        info = env.state.load().installed.get(pin)
    except Exception:
        return _noop("state_unreadable")
    if info is None or not (info.checksum_ok and info.evaluated and info.pr is not None):
        return _noop("not_evaluated")
    if any(name != env.recommended_model() for name in resident):
        return _noop("other_model_resident")

    return _do_switch(env, clock, pin, current, probe)


def _do_switch(
    env: AutobumpEnv, clock: Clock, pin: str, previous: str, probe: Probe
) -> SwitchResult:
    """Swap, restart and verify, rolling back on any failure. Holds `switch.lock` already.

    The in-flight record is cleared on each ordinary return. It is deliberately not cleared in a
    `finally`: an unexpected exception (for example a pause write failing inside the rollback)
    keeps the record so `switch`'s own handling keeps the lock and the next run heals the crash.
    """
    try:
        _record_op(env, "switch", previous, pin, previous=previous)
        _point_link(env, pin)
    except Exception:
        set_paused(env.state_dir, "switch_failed")
        _notify(env, "switch_failed")
        _clear_op(env)
        return SwitchResult("failed", "swap_error")
    try:
        _restart(env)
        verified = _verify(env, clock, pin, probe)
    except Exception:
        verified = False
    if not verified:
        return _roll_back(env, clock, previous, probe, cause="verify_failed")
    _clear_op(env)
    with contextlib.suppress(Exception):
        _prune(env, pin, previous)
    with contextlib.suppress(Exception):
        env.resolve("switched")
    return SwitchResult("switched", None, pin)


def rollback(
    *, env: AutobumpEnv, cfg: Config, probe: Probe | None = None, clock: Clock | None = None
) -> SwitchResult:
    """Repoint the link to the previous version by hand (the CLI `rollback` command).

    An operator action, so the kill switch and an existing `paused` file do not block it. It
    refuses while a weekly run or another switch is live. On success it writes `paused` as
    `manual` (so the next switcher run does not undo it) and records the version it left as the
    new previous, so a second rollback reverses the first.

    A crashed `switching` lock is settled first, as in `switch`. A `finishing` lock (a prior
    settlement that could not write its pause) is settled by this rollback itself: the manual
    move runs in the same call, since the operator is leaving the engine the lock was watching.

    Arguments:
        env: The run environment.
        cfg: The autobump config (unused beyond the signature the CLI shares with `switch`).
        probe: The orchestrator checks. Without one nothing is changed (`no_probe`), as `switch`.
        clock: Time for the verification; defaults to `env.clock`.

    Returns:
        `rolled_back` when the previous version verified, `noop` when there is no probe, nothing
        to roll back to or a lock is live, `failed` when the verification failed (`rollback_failed`,
        paused and the attention issue requested) or the link moved but the `manual` pause or the
        final state could not be written (`state_error`, attention issue requested).
    """
    clock = clock or env.clock
    if probe is None:
        return _noop("no_probe")
    if _weekly_lock_live(env):
        return _noop("weekly_lock")
    taken = _take_switch_lock(env, clock)
    if taken is None:
        return _noop("switch_lock")
    handle, took_over = taken
    result: SwitchResult | None = None
    try:
        if _weekly_lock_live(env):
            result = _noop(WEEKLY_LOCK)
            return result
        if took_over == "switching":
            result = _heal_crashed_switch(env, clock, probe)
            return result
        if took_over == "finishing":
            # A manual rollback that moves the link is itself the settlement: run it, release the
            # lock on that result (like a clean manual rollback), and drop the stale marker. But a
            # rollback that changes nothing (`up_to_date`, `no_previous`, ...) has not settled the
            # finishing lock, so verify the engine and pause as needed rather than dropping the
            # watch; `_settle_finishing` keeps or releases the lock on the engine's health.
            result = _manual_rollback(env, clock, probe)
            if result.outcome != "noop":
                _clear_settle_notified(env)
                took_over = None
                return result
            result = _settle_finishing(env, clock, probe)
            return result
        result = _manual_rollback(env, clock, probe)
        return result
    finally:
        _finish_run(env, handle, result, took_over)


def _manual_rollback(env: AutobumpEnv, clock: Clock, probe: Probe) -> SwitchResult:
    """Repoint to the recorded previous version. Holds `switch.lock`, no crash to settle.

    The record is cleared at the start (any record is a leftover) and on each ordinary return,
    never in a `finally`: an unexpected exception keeps the record so the lock stays as crash
    evidence (see `_do_switch`).
    """
    _clear_op(env)
    try:
        current = _link_version(env)
    except _Failure:
        return _noop("link_unresolved")
    previous = env.state.load().extra.get(PREVIOUS_KEY)
    if not isinstance(previous, str) or not _VERSION.fullmatch(previous):
        return _noop("no_previous")
    if previous == current:
        return _noop("up_to_date")
    if not (_version_dir(env, previous) / "bin" / "ollama").is_file():
        return _noop("previous_missing")
    try:
        _record_op(env, "rollback", current, previous)
        _point_link(env, previous)
        _restart(env)
        verified = _verify(env, clock, previous, probe)
    except Exception:
        verified = False
    if not verified:
        set_paused(env.state_dir, "rollback_failed")
        _notify(env, "rollback_failed")
        _clear_op(env)
        return SwitchResult("failed", "rollback_failed", previous)
    # Pause first: the link has moved, so the nightly switcher must not move it back.
    try:
        set_paused(env.state_dir, "manual")
    except Exception:
        # The link already moved and verified; a failed pause must not escape as a traceback.
        # Flag it and report a typed failure (the nightly switcher may move the link back).
        _notify(env, "rollback_failed")
        _clear_op(env)
        return SwitchResult("failed", "state_error", previous)
    try:
        state = env.state.load()
        state.extra[PREVIOUS_KEY] = current
        state.extra.pop(OP_KEY, None)
        env.state.save(state)
    except Exception:
        _clear_op(env)
        return SwitchResult("failed", "state_error", previous)
    return SwitchResult("rolled_back", None, previous)
