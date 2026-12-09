# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""The `sotto-autobump` command line (#53, spec sections 1, 2, 8, 11 and 12).

Subcommands: `run [--now] [--dry-run] [--version X --force]`, `tend`, `switch`, `recover`,
`rollback`, `accept` and `set-token`. `main` only parses and dispatches; every pipeline is a
committed module and every edge (keychain, GitHub, launchd, Ollama, the clone) arrives in a
`Runtime`, so tests inject fakes for all of it.

Exit codes: 0 for success and for a stand-down that is not an error (disabled, paused, a live
lock, nothing to do), so launchd shows no failure for a quiet night. 1 for any failure (a failed
stage, a fail-closed token, an unreadable config, a rolled-back switch). 2 for a usage error.

Token rule. `run` (not a dry run), `tend`, `switch` and `accept` read the token first and, on a
token error, call `fail_closed` (writes `paused`, notifies locally) and exit before any agent is
stopped. When the `paused` file already exists the exit is quiet, so a dead token does not
notify every night. `recover` and `rollback` repair or reverse state and never need the token;
they bind GitHub lazily and fall back to a local notice. The token is read from the keychain,
held in memory, and never printed, logged or put on a command line (`set-token` reads standard
input only).

Output: stderr lines only, with fixed codes and versions, never a token or a path of the user's
home.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import logging
import os
import re
import shutil
import sys
import tempfile
import urllib.parse
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any, NoReturn, TextIO

from orchestrator.eval.autobump import lock
from orchestrator.eval.autobump.anchor import build_anchor
from orchestrator.eval.autobump.apply import baseline_path
from orchestrator.eval.autobump.attention import close_attention, post_text
from orchestrator.eval.autobump.config import Config, load_config, weekly_models
from orchestrator.eval.autobump.env import LABEL_PREFIX, AutobumpEnv, SystemClock
from orchestrator.eval.autobump.github import (
    BRANCH_RE,
    PROBE_PATH,
    REMOTE_RE,
    REPO_PREFIX,
    REPO_SLUG,
    AuthError,
    GitHub,
    GitHubError,
    RawResponse,
    Transport,
    UrllibTransport,
)
from orchestrator.eval.autobump.install import urllib_fetcher
from orchestrator.eval.autobump.lock import OsProcInfo
from orchestrator.eval.autobump.pinsites import COMPARISON_PATH
from orchestrator.eval.autobump.pr import branch_name
from orchestrator.eval.autobump.pr_text import NOTICE_CODES, render_notice
from orchestrator.eval.autobump.probe import LoopbackProbe, sidecar_peer_id
from orchestrator.eval.autobump.recover import recover
from orchestrator.eval.autobump.runner import Runner, SubprocessRunner, minimal_environment
from orchestrator.eval.autobump.services import (
    Launchctl,
    OllamaClient,
    UrllibHttp,
    live_env_from_plist,
)
from orchestrator.eval.autobump.state import (
    StateCorruptError,
    StateStore,
    default_state_dir,
    paused,
)
from orchestrator.eval.autobump.suite_runner import ProcessSuiteRunner, eval_command
from orchestrator.eval.autobump.switcher import (
    Probe,
    SwitchResult,
    read_pin_from_origin,
    rollback,
    switch,
)
from orchestrator.eval.autobump.tend import tend
from orchestrator.eval.autobump.token import (
    FailClosed,
    Secret,
    TokenError,
    TokenShapeError,
    fail_closed,
    notify_local,
    read_token,
    require_unexpired,
    set_token,
)
from orchestrator.eval.autobump.weekly import (
    ANCHOR_PATH,
    COMMIT_EMAIL,
    COMMIT_NAME,
    WeeklyDeps,
    run_weekly,
)
from orchestrator.eval.baseline import from_json
from orchestrator.eval.packaged import eval_data_dir, load_comparison, recommended_tag
from orchestrator.model.tags import canonical_tag

log = logging.getLogger("sotto-autobump")

EXIT_OK = 0
EXIT_FAILURE = 1
EXIT_USAGE = 2

STATE_DIR_NAME = "sotto-autobump"
OLLAMA_URL = "http://127.0.0.1:11434"
DEFAULT_ORCH_PORT = "8000"
_LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})
OLLAMA_RELEASES = "https://api.github.com/repos/ollama/ollama/releases?per_page=50"
RESOLVE_REASONS = frozenset({"switched", "weekly_clean"})
RUN_OK = frozenset(
    {
        "pr_opened",
        "pr_skipped",
        "no_candidate",
        "unpushed",
        "disabled",
        "paused",
        "held",
        "switch_lock",
        "dry_run",
    }
)
TEND_OK = frozenset({"done", "disabled", "held", "paused"})
RECOVER_OK = frozenset({"nothing_to_do", "restored", "held"})
_VERSION = re.compile(r"\d+\.\d+\.\d+")
_CONFIG_REL = "server/orchestrator/eval/autobump/config.json"
LOCK_SPAN = timedelta(hours=1)


def _say(message: str) -> None:
    """Print one status line to stderr."""
    print(message, file=sys.stderr)


# ---------------------------------------------------------------------------
# The runtime: every edge, injected
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Runtime:
    """Everything a command touches outside its own arguments.

    Arguments:
        env: The run environment (`env.notify` and `env.resolve` are bound to the attention
            issue by `Attention`).
        repo_dir: The dedicated clone (fetched and reset to `origin/main` by the weekly run).
        load_config: Reads the autobump config.
        read_token: Reads the token from the keychain (raises `TokenError`).
        make_github: Builds the GitHub client for a token; None builds an offline client that
            cannot make a call (a dry run).
        weekly_deps: Builds the weekly edges for a config and a dry-run flag.
        probe: The switcher's orchestrator and engine checks.
        ensure_clone: Makes sure the clone exists; False when it cannot be made.
        bind_attention: Hands the GitHub client to the attention binding.
    """

    env: AutobumpEnv
    repo_dir: Path
    load_config: Callable[[], Config]
    read_token: Callable[[], Secret]
    make_github: Callable[[Secret | None], GitHub]
    weekly_deps: Callable[[Config, bool], WeeklyDeps]
    probe: Probe
    ensure_clone: Callable[[], bool]
    bind_attention: Callable[[GitHub], None] | None = None


class Attention:
    """Binds `env.notify` and `env.resolve` to the GitHub attention issue.

    A reason code maps to a fixed text through `pr_text.render_notice`; an unknown code gets the
    generic notice and is never echoed. With no GitHub client bound (or when the post fails) the
    notice goes to the macOS notification center instead. Nothing here raises.

    Arguments:
        run: The command runner (for the local notification).
    """

    def __init__(self, run: Runner) -> None:
        self._run = run
        self._gh: GitHub | None = None

    def bind(self, gh: GitHub) -> None:
        """Use this client from now on.

        Arguments:
            gh: The GitHub client.
        """
        self._gh = gh

    def notify(self, reason: str) -> None:
        """Request the attention issue with a fixed reason code.

        Arguments:
            reason: One of `pr_text.NOTICE_CODES`; anything else is a bug and gets the generic text.
        """
        if reason not in NOTICE_CODES:
            log.warning("a notice was requested with a code this version does not know")
        text = render_notice(reason)
        if self._gh is not None:
            try:
                post_text(self._gh, text)
                return
            except Exception:
                log.warning("the attention issue could not be updated; using a local notice")
        with contextlib.suppress(Exception):
            notify_local(self._run, "autobump", text.strip())

    def resolve(self, reason: str) -> None:
        """Close the attention issue after a clean outcome.

        Arguments:
            reason: `switched` or `weekly_clean`; any other code does nothing.
        """
        if reason not in RESOLVE_REASONS or self._gh is None:
            return
        try:
            close_attention(self._gh)
        except Exception:
            log.warning("the attention issue could not be closed")


# ---------------------------------------------------------------------------
# Production edges
# ---------------------------------------------------------------------------


def config_path() -> Path:
    """Locate the packaged config, the fallback when the clone has none.

    Returns:
        The path under the packaged evaluation data (`SOTTO_EVAL_DATA_DIR` overrides it).
    """
    return eval_data_dir() / "autobump" / "config.json"


def _show_origin_main(run: Runner, repo_dir: Path, rel: str) -> str | None:
    """Read a file from `origin/main` without touching the checkout; None when unreadable."""
    if not (repo_dir / ".git").exists():
        return None
    shown = run(["git", "show", f"origin/main:{rel}"], cwd=repo_dir)
    return shown.output if shown.returncode == 0 else None


def load_config_from(repo_dir: Path, run: Runner) -> Config:
    """Read the config as it stands on `origin/main`, else the packaged copy.

    A fetch comes first, so a config kill-switch merge takes effect on the next run of any
    command. A failed fetch or read falls back to the last fetched ref, then the packaged copy.

    Arguments:
        repo_dir: The dedicated clone.
        run: The command runner.

    Returns:
        The config.
    """
    if (repo_dir / ".git").exists():
        fetched = run(["git", "fetch", "--quiet", "origin", "main"], cwd=repo_dir)
        if fetched.returncode != 0:
            log.warning("origin/main could not be fetched; using the last fetched config")
    text = _show_origin_main(run, repo_dir, _CONFIG_REL)
    if text is None:
        return load_config(config_path())
    with tempfile.TemporaryDirectory() as scratch:
        path = Path(scratch) / "config.json"
        path.write_text(text, encoding="utf-8")
        return load_config(path)


def recommended_from(repo_dir: Path, run: Runner) -> str:
    """Name the recommended model: `origin/main` first, then the packaged data, then the default.

    The packaged data dir is the server's own loader (`SOTTO_EVAL_DATA_DIR`); it is absent in a
    non-editable install, so the clone's `origin/main` copy is read first. With neither, the
    documented default is used and one fixed line is logged.

    Arguments:
        repo_dir: The dedicated clone.
        run: The command runner.

    Returns:
        The recommended model tag.
    """
    text = _show_origin_main(run, repo_dir, COMPARISON_PATH)
    if text is not None:
        try:
            tag = json.loads(text)["recommended"]
            if isinstance(tag, str) and tag:
                return canonical_tag(tag)
        except (ValueError, KeyError, TypeError):
            log.warning("the comparison data on origin/main is unreadable")
    comparison = load_comparison()
    if comparison is None:
        log.warning("no comparison data found; using the default recommended model")
    return recommended_tag(comparison)


def engine_url(home: Path) -> str:
    """The Ollama address: the live agent plist's `OLLAMA_HOST` when it is loopback, else default.

    Arguments:
        home: The user's home directory.

    Returns:
        An http loopback URL.
    """
    plist = home / "Library" / "LaunchAgents" / f"{LABEL_PREFIX}.ollama.plist"
    try:
        host = live_env_from_plist(plist).get("OLLAMA_HOST", "")
    except (OSError, ValueError):
        return OLLAMA_URL
    url = host if "://" in host else f"http://{host}"
    try:
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != "http" or parts.hostname not in _LOOPBACK or parts.port is None:
            return OLLAMA_URL
    except ValueError:
        return OLLAMA_URL
    host = f"[{parts.hostname}]" if ":" in (parts.hostname or "") else parts.hostname
    return f"http://{host}:{parts.port}"


def ensure_clone(run: Runner, repo_dir: Path, remote: str) -> bool:
    """Make sure the dedicated clone exists, cloning the project's own remote when it does not.

    The remote must be `https://github.com/hey-sotto/sotto` (with or without `.git`) and no
    other form: a leading dash would be read as an option, and a foreign repository would supply
    the config and baselines the run trusts. The URL is never logged.

    Arguments:
        run: The command runner.
        repo_dir: Where the clone lives.
        remote: The source remote (`SOTTO_REPO`).

    Returns:
        True when the clone exists afterwards.
    """
    if (repo_dir / ".git").exists():
        return True
    if not remote:
        _say("autobump: no clone exists and SOTTO_REPO is not set")
        return False
    if not REMOTE_RE.fullmatch(remote):
        _say(f"autobump: SOTTO_REPO must be https://github.com/{REPO_SLUG}.git")
        return False
    repo_dir.parent.mkdir(parents=True, exist_ok=True)
    env = minimal_environment()
    env["GIT_TERMINAL_PROMPT"] = "0"
    result = run(["git", "clone", "--quiet", "--", remote, str(repo_dir)], env=env)
    if result.returncode != 0:
        _say("autobump: the clone could not be made")
        return False
    return True


def ollama_releases(transport: Transport) -> Callable[[], list[Any]]:
    """Build the reader of the Ollama releases listing (anonymous: no token leaves the keychain).

    Arguments:
        transport: A GitHub-style transport (`UrllibTransport` in production).

    Returns:
        A function returning the decoded listing.
    """

    def fetch() -> list[Any]:
        raw: RawResponse = transport.request(
            "GET",
            OLLAMA_RELEASES,
            {"Accept": "application/vnd.github+json", "User-Agent": "autobump"},
            None,
        )
        if not 200 <= raw.status < 300:
            raise GitHubError(f"the releases listing returned {raw.status}", raw.status)
        try:
            data = json.loads(raw.body)
        except ValueError:
            raise GitHubError("the releases listing is not JSON") from None
        if not isinstance(data, list):
            raise GitHubError("the releases listing is not a list")
        return data

    return fetch


class _OfflineTransport:
    """A transport for a dry run: any call is a bug, so it fails."""

    def request(
        self, method: str, url: str, headers: Mapping[str, str], body: bytes | None
    ) -> RawResponse:
        raise GitHubError("this run is offline")


def _free_bytes(path: Path) -> int:
    probe = path
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    return shutil.disk_usage(probe).free


def _ram_bytes() -> int:
    return int(os.sysconf("SC_PAGE_SIZE")) * int(os.sysconf("SC_PHYS_PAGES"))


def _uv_command() -> tuple[str, ...]:
    """The command prefix for the clone's interpreter. launchd's PATH lacks `uv`."""
    found = shutil.which("uv")
    if found is None:
        home = Path.home()
        for candidate in (
            home / ".local" / "bin" / "uv",
            Path("/opt/homebrew/bin/uv"),
            Path("/usr/local/bin/uv"),
        ):
            if candidate.is_file():
                found = str(candidate)
                break
    return (found or "uv", "run", "python")


def build_runtime(environ: Mapping[str, str] | None = None) -> Runtime:
    """Build the production runtime. Nothing is created, read from the network or run here.

    Arguments:
        environ: The process environment (`SOTTO_REPO`, `SOTTO_ORCH_PORT`); defaults to
            `os.environ`.

    Returns:
        The runtime over the user's state area, the Ollama link under `~/.local`, the loopback
        orchestrator and Ollama, and the keychain.
    """
    environ = os.environ if environ is None else environ
    run = SubprocessRunner(timeout=1800.0)
    state_dir = default_state_dir(STATE_DIR_NAME)
    repo_dir = state_dir / "clone"
    attention = Attention(run)
    home = Path.home()
    engine = engine_url(home)
    env = AutobumpEnv(
        state=StateStore(state_dir),
        state_dir=state_dir,
        lock_path=state_dir / "run.lock",
        launchctl=Launchctl(run, os.getuid()),
        ollama=OllamaClient(engine, UrllibHttp()),
        proc=OsProcInfo(run),
        clock=SystemClock(),
        link_path=home / ".local" / "ollama",
        notify=attention.notify,
        resolve=attention.resolve,
        run=run,
        recommended_model=lambda: recommended_from(repo_dir, run),
    )
    port = environ.get("SOTTO_ORCH_PORT", DEFAULT_ORCH_PORT)
    port = port if port.isdigit() else DEFAULT_ORCH_PORT

    def make_github(token: Secret | None) -> GitHub:
        if token is None:
            return GitHub(_OfflineTransport(), Secret(""), run=run, repo_dir=repo_dir)
        return GitHub(UrllibTransport(), token, run=run, repo_dir=repo_dir)

    def weekly_deps(cfg: Config, dry_run: bool) -> WeeklyDeps:
        live: dict[str, str] = {}
        if not dry_run:
            plist = home / "Library" / "LaunchAgents" / f"{env.ollama_label}.plist"
            live = live_env_from_plist(plist)  # OSError or ValueError stops the run early
        suite = ProcessSuiteRunner(
            command=eval_command(),
            ollama_host=engine,
            timeout_seconds=cfg.suite_timeout_minutes * 60.0,
            scratch=state_dir / "suite",
        )
        return WeeklyDeps(
            repo_dir=repo_dir,
            local_dir=env.link_path.parent,
            fetch_releases=ollama_releases(UrllibTransport()),
            fetch=urllib_fetcher,
            free_bytes=_free_bytes,
            suite=suite,
            ram_bytes=_ram_bytes,
            live_env=live,
            abandon=suite.cancel,
            python=_uv_command(),
        )

    socket = environ.get("SOTTO_SIDECAR_SOCKET") or str(
        home / "Library" / "Application Support" / "SOTTO" / "run" / "iroh.sock"
    )
    return Runtime(
        env=env,
        repo_dir=repo_dir,
        load_config=lambda: load_config_from(repo_dir, run),
        read_token=lambda: read_token(run),
        make_github=make_github,
        weekly_deps=weekly_deps,
        probe=LoopbackProbe(f"http://127.0.0.1:{port}", peer_id=sidecar_peer_id(Path(socket))),
        ensure_clone=lambda: ensure_clone(run, repo_dir, environ.get("SOTTO_REPO", "")),
        bind_attention=attention.bind,
    )


# ---------------------------------------------------------------------------
# Shared steps
# ---------------------------------------------------------------------------


def _plain_version(text: str) -> str:
    if not _VERSION.fullmatch(text):
        raise argparse.ArgumentTypeError("must look like X.Y.Z")
    return text


class _Parser(argparse.ArgumentParser):
    """An argument parser whose messages never hold text the user typed.

    argparse quotes the offending value in almost every error (an invalid choice, an explicit
    value given to a flag, a stray argument), and a pasted token would land on the terminal and
    in the launchd log. Every message it generates is replaced by one fixed line; the checks this
    module makes itself go through `fail` with fixed text.
    """

    def error(self, message: str) -> NoReturn:
        self.fail("invalid arguments (values are never echoed)")

    def fail(self, message: str) -> NoReturn:
        """Print the usage and a fixed message, then exit with status 2.

        Arguments:
            message: Fixed text written by this module, never user input.
        """
        self.print_usage(sys.stderr)
        self.exit(EXIT_USAGE, f"{self.prog}: error: {message}\n")


def build_parser() -> _Parser:
    """Build the argument parser.

    Returns:
        The parser. `set-token` takes no argument: the token comes from standard input only.
    """
    parser = _Parser(prog="sotto-autobump", description="The weekly Ollama engine bump (issue 53).")
    sub = parser.add_subparsers(dest="command", required=True, metavar="command")
    run = sub.add_parser("run", help="discover, measure and open the pull request")
    run.add_argument(
        "--now", action="store_true", help="accepted and ignored: a run always starts at once"
    )
    run.add_argument(
        "--dry-run", action="store_true", help="stub engine and recorded data; no agent, no GitHub"
    )
    run.add_argument("--version", type=_plain_version, help="a specific release (needs --force)")
    run.add_argument("--force", action="store_true", help="retry a version already attempted")
    sub.add_parser("tend", help="merge, update and chase open autobump pull requests")
    sub.add_parser("switch", help="move the live engine to the merged pin")
    sub.add_parser("recover", help="repair a crashed measurement window")
    sub.add_parser("rollback", help="repoint the engine link to the previous version")
    accept = sub.add_parser("accept", help="commit the pull request's baselines as the anchor")
    accept.add_argument("--version", type=_plain_version, help="the candidate version")
    sub.add_parser("set-token", help="store a new GitHub token (read from standard input)")
    return parser


def _token_failed(rt: Runtime) -> int:
    """Stop on an unreadable token: pause and notify once, unless already paused."""
    if paused(rt.env.state_dir):
        _say("autobump: the token cannot be read and autobump is already paused")
        return EXIT_OK  # a stand-down, like any other paused run
    with contextlib.suppress(FailClosed):
        fail_closed(rt.env, "token_failure")
    _say("autobump: the token cannot be read; autobump is paused")
    return EXIT_FAILURE


def _connect(rt: Runtime) -> GitHub | int:
    """Read the token and build the client, or return the exit code for a token error."""
    try:
        token = rt.read_token()
    except TokenError:
        return _token_failed(rt)
    gh = rt.make_github(token)
    if rt.bind_attention is not None:
        rt.bind_attention(gh)
    return gh


def _check_token(rt: Runtime, gh: GitHub) -> date | None:
    """Make the first GitHub call and fail closed on a bad token.

    Nothing is written here: the caller records the expiry under the run lock.

    Returns:
        The token's expiry date, or None when the command must stop (a message is printed).
    """
    try:
        gh.get(PROBE_PATH)
        expiry = gh.expiry
        if expiry is None:
            fail_closed(rt.env, "token_failure")
        return require_unexpired(rt.env, expiry, rt.env.clock.now().date())
    except AuthError:
        with contextlib.suppress(FailClosed):
            fail_closed(rt.env, "token_failure")
        _say("autobump: GitHub rejected the token; autobump is paused")
    except TokenShapeError:
        with contextlib.suppress(FailClosed):
            fail_closed(rt.env, "token_failure")
        _say("autobump: the token has no readable expiry; autobump is paused")
    except FailClosed:
        _say("autobump: the token is unusable; autobump is paused")
    except GitHubError:
        _say("autobump: GitHub could not be reached; standing down")
    return None


@contextlib.contextmanager
def _run_lock(rt: Runtime) -> Iterator[bool]:
    """Hold the run lock for a block; yields False (and holds nothing) when it is taken."""
    env = rt.env
    try:
        handle = lock.acquire(
            env.lock_path,
            phase="finishing",
            deadline=env.clock.now() + LOCK_SPAN,
            proc=env.proc,
        )
    except (lock.LockHeld, lock.LockError):
        yield False
        return
    try:
        yield True
    finally:
        handle.release()


def _record_expiry(rt: Runtime, expiry: date) -> None:
    """Save the token expiry in the state file, only while no other run holds the lock."""
    with _run_lock(rt) as held:
        if not held:
            log.info("the run lock is taken; the token expiry is recorded on a later run")
            return
        with contextlib.suppress(StateCorruptError, OSError):
            state = rt.env.state.load()
            state.token_expiry = expiry
            rt.env.state.save(state)


def _load_config(rt: Runtime) -> Config | None:
    try:
        return rt.load_config()
    except (OSError, ValueError):
        _say("autobump: the config could not be read")
        return None


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def _cmd_run(rt: Runtime, args: argparse.Namespace) -> int:
    if not rt.ensure_clone():
        return EXIT_FAILURE
    cfg = _load_config(rt)
    if cfg is None:
        return EXIT_FAILURE
    if args.dry_run:
        gh = rt.make_github(None)
    else:
        connected = _connect(rt)
        if isinstance(connected, int):
            return connected
        gh = connected
    try:
        deps = rt.weekly_deps(cfg, args.dry_run)
    except (OSError, ValueError):
        _say("autobump: the live engine agent's settings could not be read")
        return EXIT_FAILURE
    result = run_weekly(
        env=rt.env,
        gh=gh,
        cfg=cfg,
        deps=deps,
        dry_run=args.dry_run,
        force_version=args.version,
    )
    _say(f"autobump run: status={result.status} version={result.version or '-'}")
    return EXIT_OK if result.status in RUN_OK else EXIT_FAILURE


def _cmd_tend(rt: Runtime, _args: argparse.Namespace) -> int:
    cfg = _load_config(rt)
    if cfg is None:
        return EXIT_FAILURE
    connected = _connect(rt)
    if isinstance(connected, int):
        return connected
    result = tend(env=rt.env, gh=connected, cfg=cfg)
    _say(f"autobump tend: status={result.status}")
    return EXIT_OK if result.status in TEND_OK else EXIT_FAILURE


def _pin_reader(rt: Runtime) -> Callable[[], str]:
    def read() -> str:
        fetched = rt.env.run(["git", "fetch", "--quiet", "origin", "main"], cwd=rt.repo_dir)
        if fetched.returncode != 0:
            raise ValueError("could not fetch origin/main")
        return read_pin_from_origin(rt.env.run, rt.repo_dir)

    return read


def _cmd_switch(rt: Runtime, _args: argparse.Namespace) -> int:
    if not rt.ensure_clone():
        return EXIT_FAILURE
    cfg = _load_config(rt)
    if cfg is None:
        return EXIT_FAILURE
    connected = _connect(rt)
    if isinstance(connected, int):
        return connected
    expiry = _check_token(rt, connected)
    if expiry is None:
        return EXIT_FAILURE
    _record_expiry(rt, expiry)
    result = switch(env=rt.env, cfg=cfg, pin_reader=_pin_reader(rt), probe=rt.probe)
    _say(f"autobump switch: {_describe(result)}")
    return EXIT_OK if result.outcome in {"switched", "noop"} else EXIT_FAILURE


def _describe(result: SwitchResult) -> str:
    return f"outcome={result.outcome} reason={result.reason or '-'} version={result.version or '-'}"


def _bind_lazily(rt: Runtime) -> None:
    """Bind GitHub for the notices of a repair command, when the token is readable."""
    try:
        gh = rt.make_github(rt.read_token())
    except TokenError:
        log.info("no GitHub token; notices stay local")
        return
    if rt.bind_attention is not None:
        rt.bind_attention(gh)


def _cmd_recover(rt: Runtime, _args: argparse.Namespace) -> int:
    _bind_lazily(rt)
    outcome = recover(env=rt.env)
    _say(f"autobump recover: {outcome}")
    return EXIT_OK if outcome in RECOVER_OK else EXIT_FAILURE


def _cmd_rollback(rt: Runtime, _args: argparse.Namespace) -> int:
    cfg = _load_config(rt)
    if cfg is None:
        return EXIT_FAILURE
    _bind_lazily(rt)
    result = rollback(env=rt.env, cfg=cfg, probe=rt.probe)
    _say(f"autobump rollback: {_describe(result)}")
    return EXIT_OK if result.outcome == "rolled_back" else EXIT_FAILURE


def _open_prs(gh: GitHub) -> list[tuple[str, int]]:
    """List open autobump pull requests from this repository as (version, number)."""
    listing = gh.get(f"{REPO_PREFIX}pulls?state=open&per_page=100").body or []
    found: list[tuple[str, int]] = []
    for item in listing:
        head = item.get("head") or {}
        ref = head.get("ref")
        full = (head.get("repo") or {}).get("full_name")
        if isinstance(ref, str) and BRANCH_RE.fullmatch(ref) and full == REPO_SLUG:
            found.append((ref.removeprefix("autobump/ollama-"), int(item["number"])))
    return found


def _commit_env() -> dict[str, str]:
    env = minimal_environment()
    env.update(
        {
            "GIT_AUTHOR_NAME": COMMIT_NAME,
            "GIT_AUTHOR_EMAIL": COMMIT_EMAIL,
            "GIT_COMMITTER_NAME": COMMIT_NAME,
            "GIT_COMMITTER_EMAIL": COMMIT_EMAIL,
        }
    )
    return env


def _inside(root: Path, path: Path) -> bool:
    """Whether a path (symlinks resolved) stays under `root`."""
    return path.resolve().is_relative_to(root.resolve())


def _read_inside(root: Path, rel: str) -> str:
    """Read a file of the worktree, refusing one that resolves outside it."""
    path = root / rel
    if not _inside(root, path):
        raise ValueError("a file resolves outside the worktree")
    return path.read_text(encoding="utf-8")


def _cmd_accept(rt: Runtime, args: argparse.Namespace) -> int:
    if not rt.ensure_clone():
        return EXIT_FAILURE
    connected = _connect(rt)
    if isinstance(connected, int):
        return connected
    gh = connected
    if _check_token(rt, gh) is None:
        return EXIT_FAILURE
    with _run_lock(rt) as held:
        if not held:
            _say("autobump accept: another autobump run holds the lock; try again later")
            return EXIT_FAILURE
        return _accept_locked(rt, gh, args.version)


def _accept_locked(rt: Runtime, gh: GitHub, wanted: str | None) -> int:
    """Commit and push the anchor for the one open autobump pull request. Holds the run lock."""
    try:
        prs = _open_prs(gh)
    except GitHubError:
        _say("autobump accept: the pull requests could not be listed")
        return EXIT_FAILURE
    if wanted:
        prs = [p for p in prs if p[0] == wanted]
    if len(prs) != 1:
        _say(f"autobump accept: expected one open autobump pull request, found {len(prs)}")
        return EXIT_FAILURE
    version, number = prs[0]
    branch = branch_name(version)
    if not BRANCH_RE.fullmatch(branch):
        _say("autobump accept: the branch name is not an autobump branch")
        return EXIT_FAILURE
    run, repo = rt.env.run, rt.repo_dir
    root = rt.env.state_dir / "accept" / f"ollama-{version}"
    shutil.rmtree(root, ignore_errors=True)
    root.parent.mkdir(parents=True, exist_ok=True)
    made_branch = False  # the local branch is only ours to delete once `worktree add -B` made it
    try:
        if run(["git", "fetch", "--quiet", "origin", branch], cwd=repo).returncode != 0:
            _say("autobump accept: the branch could not be fetched")
            return EXIT_FAILURE
        made = run(
            ["git", "worktree", "add", "-B", branch, str(root), f"origin/{branch}"], cwd=repo
        )
        if made.returncode != 0:
            _say("autobump accept: the worktree could not be made")
            return EXIT_FAILURE
        made_branch = True
        head = run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=root)
        if head.returncode != 0 or head.output.strip() != branch:
            _say("autobump accept: the worktree is not on the autobump branch")
            return EXIT_FAILURE
        try:
            comparison = json.loads(_read_inside(root, COMPARISON_PATH))
            reports = {
                tag: from_json(_read_inside(root, baseline_path(tag)))
                for tag in weekly_models(comparison)
            }
        except (OSError, ValueError, KeyError, TypeError):
            _say("autobump accept: the branch's baselines could not be read")
            return EXIT_FAILURE
        if not reports:
            _say("autobump accept: the branch has no baselines to anchor")
            return EXIT_FAILURE
        target = root / ANCHOR_PATH
        if target.is_symlink() or not _inside(root, target):
            _say("autobump accept: the anchor file is not a regular file in the worktree")
            return EXIT_FAILURE
        anchor = build_anchor(reports, engine=version, reviewed_in=f"#{number}")
        target.write_text(json.dumps(anchor, indent=2) + "\n", encoding="utf-8")
        git_env = _commit_env()
        if run(["git", "add", "--", ANCHOR_PATH], cwd=root, env=git_env).returncode != 0:
            _say("autobump accept: the anchor could not be staged")
            return EXIT_FAILURE
        staged = run(["git", "diff", "--cached", "--name-only"], cwd=root, env=git_env)
        names = [n for n in staged.output.splitlines() if n.strip()]
        if staged.returncode != 0 or any(n != ANCHOR_PATH for n in names):
            _say("autobump accept: something other than the anchor is staged; nothing committed")
            return EXIT_FAILURE
        if not names:
            _say(f"autobump accept: already anchored version={version} pr={number}")
            return EXIT_OK
        message = (
            f"chore(eval): anchor the baselines measured on Ollama {version}\n\n"
            f"The anchor holds the pooled draws of the measurements in this branch, reviewed "
            f"in #{number}.\n"
        )
        no_hooks = ["-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null"]
        committed = run(
            ["git", *no_hooks, "commit", "--no-verify", "-F", "-"],
            cwd=root,
            env=git_env,
            input=message,
        )
        if committed.returncode != 0:
            _say("autobump accept: the commit failed")
            return EXIT_FAILURE
        try:
            pushed = gh.push_branch(branch)
        except (GitHubError, RuntimeError, ValueError):
            _say("autobump accept: the push could not be made")
            return EXIT_FAILURE
        if not pushed.ok:
            _say("autobump accept: the push was refused")
            return EXIT_FAILURE
        _say(f"autobump accept: anchored version={version} pr={number}")
        return EXIT_OK
    finally:
        with contextlib.suppress(Exception):
            run(["git", "worktree", "remove", "--force", str(root)], cwd=repo)
            if made_branch:
                run(["git", "branch", "-D", branch], cwd=repo)
        shutil.rmtree(root, ignore_errors=True)


def _cmd_set_token(rt: Runtime, stdin: TextIO) -> int:
    if stdin.isatty():
        _say("autobump set-token: pipe the token on standard input (it is never an argument)")
        return EXIT_USAGE
    try:
        set_token(stdin, rt.env.run)
    except TokenError as exc:
        _say(f"autobump set-token failed: {exc}")
        return EXIT_FAILURE
    _say("autobump set-token: stored. Clear the paused file if it exists.")
    return EXIT_OK


def main(
    argv: Sequence[str] | None = None,
    *,
    runtime: Runtime | None = None,
    stdin: TextIO | None = None,
) -> int:
    """Run the command line.

    Arguments:
        argv: The arguments after the program name; defaults to `sys.argv[1:]`.
        runtime: The edges; tests pass fakes, production builds them (`build_runtime`).
        stdin: Standard input for `set-token`; defaults to `sys.stdin`.

    Returns:
        The exit code (see the module docstring). A usage error exits through argparse with 2.
    """
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "run":
        if args.force and not args.version:
            parser.fail("--force requires --version")
        if args.version and not args.force:
            parser.fail("--version requires --force")
    logging.basicConfig(
        level=logging.INFO, stream=sys.stderr, format="%(levelname)s %(name)s: %(message)s"
    )
    rt = runtime or build_runtime()
    if args.command == "set-token":
        return _cmd_set_token(rt, stdin if stdin is not None else sys.stdin)
    handlers = {
        "run": _cmd_run,
        "tend": _cmd_tend,
        "switch": _cmd_switch,
        "recover": _cmd_recover,
        "rollback": _cmd_rollback,
        "accept": _cmd_accept,
    }
    return handlers[args.command](rt, args)


if __name__ == "__main__":
    sys.exit(main())
