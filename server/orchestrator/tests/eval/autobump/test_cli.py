# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""The `sotto-autobump` command line (#53, spec sections 1, 2, 8, 11 and 12).

Every edge is injected: the runtime, the pipelines and the keychain are fakes, HOME is the
scratch tree, and nothing touches the network, launchd, Ollama or the real keychain.
"""

from __future__ import annotations

import dataclasses
import io
import json
import re
import tomllib
from collections.abc import Mapping, Sequence
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from orchestrator.eval.autobump import cli, lock
from orchestrator.eval.autobump import pr_text as pt
from orchestrator.eval.autobump.anchor import build_anchor
from orchestrator.eval.autobump.config import Config
from orchestrator.eval.autobump.github import GitHub, GitHubError, RawResponse
from orchestrator.eval.autobump.runner import RunResult
from orchestrator.eval.autobump.services import OllamaClient, UrllibHttp
from orchestrator.eval.autobump.state import PAUSE_REASON_CODES, set_paused
from orchestrator.eval.autobump.switcher import SwitchResult
from orchestrator.eval.autobump.tend import TendResult
from orchestrator.eval.autobump.token import KEYCHAIN_ACCOUNT, KEYCHAIN_SERVICE, Secret, TokenError
from orchestrator.eval.autobump.weekly import ANCHOR_PATH, WeeklyResult
from orchestrator.eval.packaged import recommended_tag

from .fakes import FakeProc
from .fakes_weekly import NEW, RECOMMENDED, GitRunner, MakeReport, WeeklyRig, make_cfg
from .shim import TOKEN_VALUE, FakeRun

REPO_ROOT = Path(__file__).resolve().parents[5]
ORCH_ROOT = REPO_ROOT / "server" / "orchestrator"
BRANCH = f"autobump/ollama-{NEW}"
ISSUES = "/repos/hey-sotto/sotto/issues"


@pytest.fixture
def rig(tmp_path: Path, make_report: MakeReport, monkeypatch: pytest.MonkeyPatch) -> WeeklyRig:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    return WeeklyRig(tmp_path, make_report)


class FakeProbe:
    """A probe that records its calls."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def health_loaded(self, model: str) -> bool:
        self.calls.append(("health", model))
        return True

    def complete_one_token(self, model: str) -> bool:
        self.calls.append(("complete", model))
        return True


def _no_token() -> Secret:
    raise AssertionError("the token must not be read here")


def runtime(rig: WeeklyRig, **over: Any) -> cli.Runtime:
    """A runtime over the rig; override any field by keyword."""
    github_calls: list[Secret | None] = over.pop("github_calls", [])

    def make_github(token: Secret | None) -> GitHub:
        github_calls.append(token)
        return rig.gh()

    fields: dict[str, Any] = {
        "env": rig.env(),
        "repo_dir": rig.repo,
        "load_config": lambda: make_cfg(),
        "read_token": lambda: Secret(TOKEN_VALUE),
        "make_github": make_github,
        "weekly_deps": lambda cfg, dry_run: rig.deps(),
        "probe": FakeProbe(),
        "ensure_clone": lambda: True,
    }
    fields.update(over)
    return cli.Runtime(**fields)


def boom(*_a: Any, **_k: Any) -> Any:
    raise AssertionError("the pipeline must not run")


# --- parser -----------------------------------------------------------------------------------


def test_parser_exposes_all_subcommands() -> None:
    parser = cli.build_parser()
    commands = {
        "run": ["run"],
        "tend": ["tend"],
        "switch": ["switch"],
        "recover": ["recover"],
        "rollback": ["rollback"],
        "accept": ["accept"],
        "set-token": ["set-token"],
    }
    for name, argv in commands.items():
        assert parser.parse_args(argv).command == name
    args = parser.parse_args(["run", "--now", "--dry-run", "--version", "0.41.2", "--force"])
    assert (args.now, args.dry_run, args.version, args.force) == (True, True, "0.41.2", True)


def test_main_help_exits_zero(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stop:
        cli.main(["--help"])
    assert stop.value.code == 0
    assert "set-token" in capsys.readouterr().out


def test_force_requires_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stop:
        cli.main(["run", "--force"])
    assert stop.value.code == 2
    assert "--version" in capsys.readouterr().err


def test_version_requires_force() -> None:
    with pytest.raises(SystemExit) as stop:
        cli.main(["run", "--version", "0.41.2"])
    assert stop.value.code == 2


def test_version_must_be_plain() -> None:
    with pytest.raises(SystemExit) as stop:
        cli.main(["run", "--version", "../x", "--force"])
    assert stop.value.code == 2


# --- run --------------------------------------------------------------------------------------


def test_run_dry_run_flag_reaches_pipeline(rig: WeeklyRig, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def fake(**kw: Any) -> WeeklyResult:
        seen.update(kw)
        return WeeklyResult("dry_run", NEW)

    monkeypatch.setattr(cli, "run_weekly", fake)
    calls: list[Secret | None] = []
    rt = runtime(rig, read_token=_no_token, github_calls=calls)
    assert cli.main(["run", "--dry-run"], runtime=rt) == 0
    assert seen["dry_run"] is True and seen["force_version"] is None
    assert calls == [None]  # an offline client: a dry run makes no GitHub call


def test_run_passes_force_version(rig: WeeklyRig, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def fake(**kw: Any) -> WeeklyResult:
        seen.update(kw)
        return WeeklyResult("pr_opened", NEW)

    monkeypatch.setattr(cli, "run_weekly", fake)
    assert cli.main(["run", "--now", "--version", NEW, "--force"], runtime=runtime(rig)) == 0
    assert seen["force_version"] == NEW and seen["dry_run"] is False
    assert seen["deps"].repo_dir == rig.repo


@pytest.mark.parametrize(
    ("status", "code"),
    [
        ("pr_opened", 0),
        ("pr_skipped", 0),
        ("no_candidate", 0),
        ("unpushed", 0),
        ("disabled", 0),
        ("paused", 0),
        ("held", 0),
        ("switch_lock", 0),
        ("dry_run", 0),
        ("no_pr", 1),
        ("restore_failed", 1),
        ("state_corrupt", 1),
        ("token_failure", 1),
        ("github_error", 1),
        ("fetch_failed", 1),
        ("download_failed", 1),
        ("worktree_failed", 1),
        ("settings_mismatch", 1),
    ],
)
def test_run_exit_codes(
    rig: WeeklyRig, monkeypatch: pytest.MonkeyPatch, status: str, code: int
) -> None:
    monkeypatch.setattr(cli, "run_weekly", lambda **kw: WeeklyResult(status, None))  # type: ignore[arg-type]
    assert cli.main(["run"], runtime=runtime(rig)) == code


def test_run_stops_when_the_clone_cannot_be_made(
    rig: WeeklyRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "run_weekly", boom)
    assert cli.main(["run"], runtime=runtime(rig, ensure_clone=lambda: False)) == 1


def test_run_stops_when_the_config_is_unreadable(
    rig: WeeklyRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    def bad() -> Config:
        raise ValueError("config key 'x' is bad")

    monkeypatch.setattr(cli, "run_weekly", boom)
    assert cli.main(["run"], runtime=runtime(rig, load_config=bad)) == 1
    assert rig.launchctl.calls == []


# --- token first ------------------------------------------------------------------------------


def _bad_token() -> Secret:
    raise TokenError("could not read the token from the keychain (exit 44)")


@pytest.mark.parametrize(
    "argv", [["run"], ["tend"], ["switch"], ["accept", "--version", NEW]], ids=lambda a: a[0]
)
def test_a_token_error_exits_before_any_agent_is_touched(
    rig: WeeklyRig, monkeypatch: pytest.MonkeyPatch, argv: list[str]
) -> None:
    for name in ("run_weekly", "tend", "switch", "recover", "rollback"):
        monkeypatch.setattr(cli, name, boom)
    assert cli.main(argv, runtime=runtime(rig, read_token=_bad_token)) == 1
    assert (rig.dir / "paused").read_text() == "token_failure\n"
    assert rig.launchctl.calls == []
    assert any(c[0] == "osascript" for c in rig.git.calls)  # the local notification


def test_a_token_error_while_already_paused_does_not_notify_again(
    rig: WeeklyRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_paused(rig.dir, "manual")
    monkeypatch.setattr(cli, "run_weekly", boom)
    assert cli.main(["run"], runtime=runtime(rig, read_token=_bad_token)) == 0
    assert (rig.dir / "paused").read_text() == "manual\n"
    assert not any(c[0] == "osascript" for c in rig.git.calls)


def test_an_expired_token_fails_closed_for_the_switcher(
    rig: WeeklyRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.transport.headers = {"github-authentication-token-expiration": "2020-01-01 00:00:00 UTC"}
    monkeypatch.setattr(cli, "switch", boom)
    assert cli.main(["switch"], runtime=runtime(rig)) == 1
    assert (rig.dir / "paused").read_text() == "token_failure\n"
    assert rig.launchctl.calls == []


def test_a_rejected_token_fails_closed_for_the_switcher(
    rig: WeeklyRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.transport.handler = lambda m, p, b: (401, {})
    monkeypatch.setattr(cli, "switch", boom)
    assert cli.main(["switch"], runtime=runtime(rig)) == 1
    assert (rig.dir / "paused").read_text() == "token_failure\n"


# --- tend, switch, recover, rollback ----------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "code"),
    [
        ("done", 0),
        ("disabled", 0),
        ("held", 0),
        ("paused", 0),
        ("restore_failed", 1),
        ("token_failure", 1),
        ("state_corrupt", 1),
        ("github_error", 1),
    ],
)
def test_tend_runs_and_maps_its_status(
    rig: WeeklyRig, monkeypatch: pytest.MonkeyPatch, status: str, code: int
) -> None:
    seen: dict[str, Any] = {}

    def fake(**kw: Any) -> TendResult:
        seen.update(kw)
        return TendResult(status)  # type: ignore[arg-type]

    monkeypatch.setattr(cli, "tend", fake)
    assert cli.main(["tend"], runtime=runtime(rig)) == code
    assert seen["env"].state_dir == rig.dir


@pytest.mark.parametrize(
    ("result", "code"),
    [
        (SwitchResult("switched", None, NEW), 0),
        (SwitchResult("noop", "up_to_date"), 0),
        (SwitchResult("rolled_back", "verify_failed", "0.41.1"), 1),
        (SwitchResult("failed", "rollback_failed"), 1),
    ],
)
def test_switch_wires_the_pin_and_the_probe(
    rig: WeeklyRig, monkeypatch: pytest.MonkeyPatch, result: SwitchResult, code: int
) -> None:
    seen: dict[str, Any] = {}

    def fake(**kw: Any) -> SwitchResult:
        seen.update(kw)
        return result

    monkeypatch.setattr(cli, "switch", fake)
    probe = FakeProbe()
    assert cli.main(["switch"], runtime=runtime(rig, probe=probe)) == code
    assert seen["probe"] is probe
    assert seen["pin_reader"]() == "0.41.1"  # `git fetch` then `git show origin/main:...`
    fetches = [c for c in rig.git.git if c[1] == "fetch"]
    assert fetches and "origin" in fetches[0]
    # The first GitHub call recorded the expiry before the switcher could stop anything.
    assert rig.paths[0] == ("GET", "/repos/hey-sotto/sotto/pulls?state=open&per_page=1")


def test_switch_pin_reader_fails_when_the_fetch_fails(
    rig: WeeklyRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, Any] = {}
    monkeypatch.setattr(cli, "switch", lambda **kw: seen.update(kw) or SwitchResult("noop"))
    rig.git.fetch_rc = 1
    cli.main(["switch"], runtime=runtime(rig))
    with pytest.raises(ValueError, match="origin/main"):
        seen["pin_reader"]()


@pytest.mark.parametrize(
    ("outcome", "code"),
    [("nothing_to_do", 0), ("restored", 0), ("held", 0), ("failed", 1)],
)
def test_recover_runs_with_a_dead_token(
    rig: WeeklyRig, monkeypatch: pytest.MonkeyPatch, outcome: str, code: int
) -> None:
    monkeypatch.setattr(cli, "recover", lambda *, env: outcome)
    assert cli.main(["recover"], runtime=runtime(rig, read_token=_bad_token)) == code
    assert not (rig.dir / "paused").exists()  # a dead token never blocks a repair


@pytest.mark.parametrize(
    ("result", "code"),
    [
        (SwitchResult("rolled_back", None, "0.41.1"), 0),
        (SwitchResult("noop", "no_previous"), 1),
        (SwitchResult("failed", "rollback_failed"), 1),
    ],
)
def test_rollback_wires_the_probe_and_runs_with_a_dead_token(
    rig: WeeklyRig, monkeypatch: pytest.MonkeyPatch, result: SwitchResult, code: int
) -> None:
    seen: dict[str, Any] = {}

    def fake(**kw: Any) -> SwitchResult:
        seen.update(kw)
        return result

    monkeypatch.setattr(cli, "rollback", fake)
    probe = FakeProbe()
    rt = runtime(rig, probe=probe, read_token=_bad_token)
    assert cli.main(["rollback"], runtime=rt) == code
    assert seen["probe"] is probe


def test_run_accepts_now_with_dry_run(rig: WeeklyRig, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}
    monkeypatch.setattr(cli, "run_weekly", lambda **kw: seen.update(kw) or WeeklyResult("dry_run"))
    assert cli.main(["run", "--now", "--dry-run"], runtime=runtime(rig)) == 0
    assert seen["dry_run"] is True


def test_switch_records_the_token_expiry_under_the_run_lock(
    rig: WeeklyRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    held: list[bool] = []

    def fake(**kw: Any) -> SwitchResult:
        held.append((rig.dir / "run.lock").exists())
        return SwitchResult("noop", "up_to_date")

    monkeypatch.setattr(cli, "switch", fake)
    assert cli.main(["switch"], runtime=runtime(rig)) == 0
    assert held == [False]  # the lock is released before the switcher takes its own
    assert rig.store.load().token_expiry is not None
    assert not (rig.dir / "run.lock").exists()


def test_switch_leaves_the_state_alone_while_a_run_holds_the_lock(
    rig: WeeklyRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "switch", lambda **kw: SwitchResult("noop", "weekly_lock"))
    env = rig.env()
    rig.proc.table[200] = "t200"
    lock.acquire(
        env.lock_path,
        phase="window",
        deadline=env.clock.now() + timedelta(hours=2),
        proc=FakeProc(own=200, table=rig.proc.table),
    )
    assert cli.main(["switch"], runtime=runtime(rig, env=env)) == 0
    assert rig.store.load().token_expiry is None
    assert env.lock_path.exists()


# --- set-token --------------------------------------------------------------------------------


class KeychainRun:
    """A fake `security` that stores what it is given on stdin and hands it back."""

    def __init__(self) -> None:
        self.calls: list[tuple[list[str], str | None]] = []
        self.stored: str | None = None

    def __call__(
        self,
        argv: Sequence[str],
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
        input: str | None = None,
    ) -> RunResult:
        self.calls.append((list(argv), input))
        if "add-generic-password" in argv:
            self.stored = (input or "").strip()
            return RunResult(0, "")
        if "find-generic-password" in argv:
            return RunResult(0, f"{self.stored}\n")
        return RunResult(1, "")


def test_set_token_reads_stdin_only(
    rig: WeeklyRig, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    keychain = KeychainRun()
    env = rig.env()
    rt = runtime(rig, env=dataclasses.replace(env, run=keychain), read_token=_no_token)
    assert cli.main(["set-token"], runtime=rt, stdin=io.StringIO(TOKEN_VALUE + "\n")) == 0
    assert keychain.stored == TOKEN_VALUE
    argv = [a for call, _ in keychain.calls for a in call]
    assert TOKEN_VALUE not in " ".join(argv)
    assert KEYCHAIN_SERVICE in argv and KEYCHAIN_ACCOUNT in argv
    seen = capsys.readouterr()
    assert TOKEN_VALUE not in seen.out + seen.err


@pytest.mark.parametrize(
    "argv",
    [
        ["set-token", TOKEN_VALUE],
        ["set-token", f"--x={TOKEN_VALUE}"],
        [TOKEN_VALUE],
        ["run", f"--dry-run={TOKEN_VALUE}"],
        ["run", f"--force={TOKEN_VALUE}"],
        ["run", f"--now={TOKEN_VALUE}"],
        ["run", "--version", TOKEN_VALUE, "--force"],
        ["accept", "--version", TOKEN_VALUE],
        ["run", TOKEN_VALUE],
    ],
)
def test_the_parser_never_echoes_an_argument(
    argv: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as stop:
        cli.main(argv)
    assert stop.value.code == 2
    seen = capsys.readouterr()
    assert TOKEN_VALUE not in seen.out + seen.err
    assert "usage:" in seen.err


def test_set_token_refuses_a_terminal(rig: WeeklyRig, capsys: pytest.CaptureFixture[str]) -> None:
    class Tty(io.StringIO):
        def isatty(self) -> bool:
            return True

    assert cli.main(["set-token"], runtime=runtime(rig), stdin=Tty("x\n")) == 2
    assert "standard input" in capsys.readouterr().err


def test_set_token_reports_a_refusal_without_the_value(
    rig: WeeklyRig, capsys: pytest.CaptureFixture[str]
) -> None:
    class Refusing(KeychainRun):
        def __call__(self, argv: Sequence[str], *a: Any, **k: Any) -> RunResult:
            return RunResult(45, "")

    env = dataclasses.replace(rig.env(), run=Refusing())
    rt = runtime(rig, env=env)
    assert cli.main(["set-token"], runtime=rt, stdin=io.StringIO(TOKEN_VALUE + "\n")) == 1
    seen = capsys.readouterr()
    assert TOKEN_VALUE not in seen.out + seen.err


def test_set_token_with_empty_input_fails(rig: WeeklyRig) -> None:
    assert cli.main(["set-token"], runtime=runtime(rig), stdin=io.StringIO("\n")) == 1


# --- accept -----------------------------------------------------------------------------------


class AcceptRunner(GitRunner):
    """Captures the anchor file as it stands when `git add` runs.

    Arguments:
        make_report: The report builder.
        staged: What `git diff --cached --name-only` lists after the add.
        head: The branch name `git rev-parse --abbrev-ref HEAD` reports in the worktree.
    """

    def __init__(
        self,
        make_report: MakeReport,
        *,
        staged: str = ANCHOR_PATH + "\n",
        head: str = BRANCH,
    ) -> None:
        super().__init__(make_report)
        self.anchors: list[dict[str, Any]] = []
        self.inputs_by_call: list[tuple[list[str], str | None]] = []
        self.staged = staged
        self.head = head

    def __call__(
        self,
        argv: Sequence[str],
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
        input: str | None = None,
    ) -> RunResult:
        args = list(argv)
        if args[:2] == ["git", "add"] and cwd is not None:
            self.anchors.append(json.loads((cwd / ANCHOR_PATH).read_text(encoding="utf-8")))
        self.inputs_by_call.append((args, input))
        if args[:3] == ["git", "diff", "--cached"]:
            return RunResult(0, self.staged)
        if args[:3] == ["git", "rev-parse", "--abbrev-ref"]:
            return RunResult(0, self.head + "\n")
        return super().__call__(argv, cwd, env, input)

    def ran(self, *prefix: str) -> list[list[str]]:
        return [a for a, _ in self.inputs_by_call if a[: len(prefix)] == list(prefix)]


def _pr_listing(*refs: str) -> Any:
    def handler(method: str, path: str, body: Any) -> tuple[int, Any]:
        if method == "GET" and "pulls?state=open" in path:
            return 200, [
                {
                    "number": 77 + i,
                    "head": {"ref": ref, "repo": {"full_name": "hey-sotto/sotto"}},
                }
                for i, ref in enumerate(refs)
            ]
        return 200, {}

    return handler


def test_accept_writes_anchor_from_pr_baselines(
    rig: WeeklyRig, make_report: MakeReport, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.git = AcceptRunner(make_report)
    rig.transport.handler = _pr_listing(BRANCH)
    rt = runtime(rig, env=rig.env())
    assert cli.main(["accept", "--version", NEW], runtime=rt) == 0
    expected = build_anchor({RECOMMENDED: rig.git.reference()}, engine=NEW, reviewed_in="#77")
    assert rig.git.anchors == [json.loads(json.dumps(expected))]
    git = [a for a, _ in rig.git.inputs_by_call if a[0] == "git"]
    fetch = next(a for a in git if a[1] == "fetch")
    assert BRANCH in fetch
    add = next(a for a in git if a[1] == "add")
    assert add[-1] == ANCHOR_PATH
    commit_call = next((a, i) for a, i in rig.git.inputs_by_call if "commit" in a)
    assert "--no-verify" in commit_call[0]
    subject = (commit_call[1] or "").splitlines()[0]
    assert subject.startswith("chore(eval): ") and NEW in subject
    assert not re.search(r"claude|co-authored|\u2014", commit_call[1] or "", re.IGNORECASE)
    pushes = rig.push_run.pushes
    assert len(pushes) == 1
    assert f"refs/heads/{BRANCH}:refs/heads/{BRANCH}" in pushes[0][0]
    assert any(a[1:3] == ["worktree", "remove"] for a in git)


def test_accept_finds_the_single_open_pr_without_a_version(
    rig: WeeklyRig, make_report: MakeReport
) -> None:
    rig.git = AcceptRunner(make_report)
    rig.transport.handler = _pr_listing("feature/other", BRANCH)
    assert cli.main(["accept"], runtime=runtime(rig, env=rig.env())) == 0
    assert rig.git.anchors[0]["engine"] == NEW and rig.git.anchors[0]["reviewed_in"] == "#78"


def test_accept_refuses_when_there_is_no_pr(rig: WeeklyRig, make_report: MakeReport) -> None:
    rig.git = AcceptRunner(make_report)
    rig.transport.handler = _pr_listing("feature/other")
    assert cli.main(["accept", "--version", NEW], runtime=runtime(rig, env=rig.env())) == 1
    assert rig.git.anchors == [] and rig.push_run.pushes == []


def test_accept_refuses_two_candidate_prs_without_a_version(
    rig: WeeklyRig, make_report: MakeReport
) -> None:
    rig.git = AcceptRunner(make_report)
    rig.transport.handler = _pr_listing(BRANCH, "autobump/ollama-0.41.3")
    assert cli.main(["accept"], runtime=runtime(rig, env=rig.env())) == 1
    assert rig.push_run.pushes == []


def test_accept_does_not_push_when_the_commit_fails(
    rig: WeeklyRig, make_report: MakeReport
) -> None:
    class NoCommit(AcceptRunner):
        def __call__(self, argv: Sequence[str], *a: Any, **k: Any) -> RunResult:
            if "commit" in list(argv):
                return RunResult(1, "")
            return super().__call__(argv, *a, **k)

    rig.git = NoCommit(make_report)
    rig.transport.handler = _pr_listing(BRANCH)
    assert cli.main(["accept", "--version", NEW], runtime=runtime(rig, env=rig.env())) == 1
    assert rig.push_run.pushes == []


def test_accept_reports_a_refused_push(rig: WeeklyRig, make_report: MakeReport) -> None:
    rig.git = AcceptRunner(make_report)
    rig.transport.handler = _pr_listing(BRANCH)
    rig.push_run = FakeRun(result=RunResult(1, "rejected"))
    assert cli.main(["accept", "--version", NEW], runtime=runtime(rig, env=rig.env())) == 1


def test_accept_stops_when_a_baseline_is_missing(rig: WeeklyRig, make_report: MakeReport) -> None:
    class NoBaseline(AcceptRunner):
        def _build_tree(self, root: Path) -> None:
            super()._build_tree(root)
            for path in (root / "server/orchestrator/eval/baselines").rglob("*.json"):
                path.unlink()

    rig.git = NoBaseline(make_report)
    rig.transport.handler = _pr_listing(BRANCH)
    assert cli.main(["accept", "--version", NEW], runtime=runtime(rig, env=rig.env())) == 1
    assert rig.git.anchors == [] and rig.push_run.pushes == []


def test_accept_keeps_the_local_branch_when_it_never_made_the_worktree(
    rig: WeeklyRig, make_report: MakeReport
) -> None:
    rig.git = AcceptRunner(make_report)
    rig.git.fetch_rc = 1
    rig.transport.handler = _pr_listing(BRANCH)
    assert cli.main(["accept", "--version", NEW], runtime=runtime(rig, env=rig.env())) == 1
    assert rig.git.ran("git", "branch", "-D") == []


def test_the_version_hint_holds_no_number(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        cli.main(["run", "--version", "bad", "--force"])
    assert not re.search(r"\d+\.\d+\.\d+", capsys.readouterr().err)


def test_the_env_example_states_the_probe_socket_and_port_limits() -> None:
    text = (REPO_ROOT / "deploy" / "mac-mini" / "sotto-mini.env.example").read_text()
    assert "run/iroh.sock" in text
    assert "port 8000" in text
    assert "not supported today" in text


def _fork_listing(head: Any) -> Any:
    def handler(method: str, path: str, body: Any) -> tuple[int, Any]:
        if method == "GET" and "pulls?state=open" in path:
            return 200, [{"number": 5, "head": head}]
        return 200, {}

    return handler


@pytest.mark.parametrize(
    "head",
    [
        {"ref": BRANCH, "repo": {"full_name": "someone-else/sotto"}},
        {"ref": BRANCH, "repo": None},
        {"ref": BRANCH},
        {"ref": "autobump/ollama-0.41.2/../x", "repo": {"full_name": "hey-sotto/sotto"}},
    ],
)
def test_accept_ignores_a_fork_or_a_foreign_branch(
    rig: WeeklyRig, make_report: MakeReport, head: Any
) -> None:
    rig.git = AcceptRunner(make_report)
    rig.transport.handler = _fork_listing(head)
    assert cli.main(["accept", "--version", NEW], runtime=runtime(rig, env=rig.env())) == 1
    assert rig.git.ran("git", "worktree", "add") == [] and rig.push_run.pushes == []


def test_accept_stages_only_the_anchor_and_removes_the_local_branch(
    rig: WeeklyRig, make_report: MakeReport
) -> None:
    rig.git = AcceptRunner(make_report)
    rig.transport.handler = _pr_listing(BRANCH)
    assert cli.main(["accept", "--version", NEW], runtime=runtime(rig, env=rig.env())) == 0
    assert rig.git.ran("git", "add") == [["git", "add", "--", ANCHOR_PATH]]
    assert rig.git.ran("git", "branch", "-D") == [["git", "branch", "-D", BRANCH]]


@pytest.mark.parametrize("staged", [ANCHOR_PATH + "\nCLAUDE.md\n", "CLAUDE.md\n"])
def test_accept_refuses_to_commit_anything_but_the_anchor(
    rig: WeeklyRig, make_report: MakeReport, staged: str
) -> None:
    rig.git = AcceptRunner(make_report, staged=staged)
    rig.transport.handler = _pr_listing(BRANCH)
    assert cli.main(["accept", "--version", NEW], runtime=runtime(rig, env=rig.env())) == 1
    assert not [a for a, _ in rig.git.inputs_by_call if "commit" in a]
    assert rig.push_run.pushes == []


def test_accept_is_idempotent_when_the_anchor_is_already_committed(
    rig: WeeklyRig, make_report: MakeReport
) -> None:
    rig.git = AcceptRunner(make_report, staged="")
    rig.transport.handler = _pr_listing(BRANCH)
    assert cli.main(["accept", "--version", NEW], runtime=runtime(rig, env=rig.env())) == 0
    assert not [a for a, _ in rig.git.inputs_by_call if "commit" in a]
    assert rig.push_run.pushes == []


def test_accept_refuses_a_worktree_that_is_not_on_the_autobump_branch(
    rig: WeeklyRig, make_report: MakeReport
) -> None:
    rig.git = AcceptRunner(make_report, head="main")
    rig.transport.handler = _pr_listing(BRANCH)
    assert cli.main(["accept", "--version", NEW], runtime=runtime(rig, env=rig.env())) == 1
    assert rig.git.anchors == [] and rig.push_run.pushes == []


def test_accept_refuses_a_symlinked_anchor(rig: WeeklyRig, make_report: MakeReport) -> None:
    class Linked(AcceptRunner):
        def _build_tree(self, root: Path) -> None:
            super()._build_tree(root)
            target = root.parent / "outside.json"
            target.write_text("{}")
            (root / ANCHOR_PATH).unlink()
            (root / ANCHOR_PATH).symlink_to(target)

    rig.git = Linked(make_report)
    rig.transport.handler = _pr_listing(BRANCH)
    assert cli.main(["accept", "--version", NEW], runtime=runtime(rig, env=rig.env())) == 1
    assert (rig.tmp / "state" / "accept" / "outside.json").read_text() == "{}"
    assert rig.push_run.pushes == []


def test_accept_refuses_a_baseline_that_resolves_outside_the_worktree(
    rig: WeeklyRig, make_report: MakeReport
) -> None:
    class Linked(AcceptRunner):
        def _build_tree(self, root: Path) -> None:
            super()._build_tree(root)
            path = next((root / "server/orchestrator/eval/baselines").rglob("*.json"))
            outside = root.parent / "baseline.json"
            outside.write_text(path.read_text())
            path.unlink()
            path.symlink_to(outside)

    rig.git = Linked(make_report)
    rig.transport.handler = _pr_listing(BRANCH)
    assert cli.main(["accept", "--version", NEW], runtime=runtime(rig, env=rig.env())) == 1
    assert rig.git.anchors == []


def test_accept_reports_a_push_the_client_refuses(rig: WeeklyRig, make_report: MakeReport) -> None:
    rig.git = AcceptRunner(make_report)
    rig.transport.handler = _pr_listing(BRANCH)
    rig.push_run = FakeRun(remote="https://example.invalid/x.git")
    assert cli.main(["accept", "--version", NEW], runtime=runtime(rig, env=rig.env())) == 1


def test_accept_takes_the_run_lock_and_releases_it(rig: WeeklyRig, make_report: MakeReport) -> None:
    seen: list[bool] = []

    class Watching(AcceptRunner):
        def __call__(self, argv: Sequence[str], *a: Any, **k: Any) -> RunResult:
            if list(argv)[:3] == ["git", "worktree", "add"]:
                seen.append((rig.dir / "run.lock").exists())
            return super().__call__(argv, *a, **k)

    rig.git = Watching(make_report)
    rig.transport.handler = _pr_listing(BRANCH)
    assert cli.main(["accept", "--version", NEW], runtime=runtime(rig, env=rig.env())) == 0
    assert seen == [True]
    assert not (rig.dir / "run.lock").exists()


def test_accept_stands_down_while_another_run_holds_the_lock(
    rig: WeeklyRig, make_report: MakeReport, capsys: pytest.CaptureFixture[str]
) -> None:
    rig.git = AcceptRunner(make_report)
    rig.transport.handler = _pr_listing(BRANCH)
    env = rig.env()
    rig.proc.table[200] = "t200"
    lock.acquire(
        env.lock_path,
        phase="window",
        deadline=env.clock.now() + timedelta(hours=2),
        proc=FakeProc(own=200, table=rig.proc.table),
    )
    assert cli.main(["accept", "--version", NEW], runtime=runtime(rig, env=env)) == 1
    assert "lock" in capsys.readouterr().err
    assert rig.git.ran("git", "worktree") == [] and rig.push_run.pushes == []
    assert env.lock_path.exists()  # the other run's lock is untouched


# --- attention issue binding ------------------------------------------------------------------


def _issue_handler(open_issue: bool, posted: list[tuple[str, str, Any]]) -> Any:
    def handler(method: str, path: str, body: Any) -> tuple[int, Any]:
        posted.append((method, path, body))
        if method == "GET" and "/issues?" in path:
            if open_issue:
                return 200, [{"number": 9, "title": pt.ATTENTION_TITLE}]
            return 200, []
        return 200, {"number": 9}

    return handler


KNOWN_REASONS = [
    "needs_review",
    "stale_pr",
    "settings_mismatch",
    "state_corrupt",
    "worktree_failed",
    "lock_lost",
    "engine_signature_changed",
    "restore_failed",
    "restart_failed",
    "switch_failed",
    "rollback_failed",
    "token_failure",
    "manual",
]


@pytest.mark.parametrize("reason", KNOWN_REASONS)
def test_notify_comments_the_typed_text_on_the_attention_issue(rig: WeeklyRig, reason: str) -> None:
    posted: list[tuple[str, str, Any]] = []
    rig.transport.handler = _issue_handler(True, posted)
    attention = cli.Attention(run=rig.git)
    attention.bind(rig.gh())
    attention.notify(reason)
    comment = [p for p in posted if p[0] == "POST"]
    assert comment == [("POST", f"{ISSUES}/9/comments", {"body": pt.render_notice(reason)})]
    assert pt.render_notice(reason) != pt.render_notice("not_a_reason")


def test_notify_opens_the_issue_when_none_is_open(rig: WeeklyRig) -> None:
    posted: list[tuple[str, str, Any]] = []
    rig.transport.handler = _issue_handler(False, posted)
    attention = cli.Attention(run=rig.git)
    attention.bind(rig.gh())
    attention.notify("stale_pr")
    created = [p for p in posted if p[0] == "POST"]
    assert created[0][1] == ISSUES
    assert created[0][2]["title"] == pt.ATTENTION_TITLE
    assert created[0][2]["labels"] == [pt.ATTENTION_LABEL]


def test_an_unknown_reason_gets_the_generic_typed_notice(
    rig: WeeklyRig, caplog: pytest.LogCaptureFixture
) -> None:
    posted: list[tuple[str, str, Any]] = []
    rig.transport.handler = _issue_handler(True, posted)
    attention = cli.Attention(run=rig.git)
    attention.bind(rig.gh())
    attention.notify("a_new_code /Users/someone/x")
    body = next(p for p in posted if p[0] == "POST")[2]["body"]
    assert body == pt.render_notice("a_new_code /Users/someone/x") == pt.GENERIC_NOTICE
    assert "Users" not in body and "a_new_code" not in body


def test_notify_without_github_falls_back_to_a_local_notice(rig: WeeklyRig) -> None:
    attention = cli.Attention(run=rig.git)
    attention.notify("restore_failed")
    assert any(c[0] == "osascript" for c in rig.git.calls)


def test_notify_never_raises_on_a_github_failure(rig: WeeklyRig) -> None:
    def failing(method: str, path: str, body: Any) -> tuple[int, Any]:
        return 500, {}

    rig.transport.handler = failing
    attention = cli.Attention(run=rig.git)
    attention.bind(rig.gh())
    attention.notify("switch_failed")  # must not raise


def test_resolve_closes_the_open_issue_for_a_clean_outcome(rig: WeeklyRig) -> None:
    posted: list[tuple[str, str, Any]] = []
    rig.transport.handler = _issue_handler(True, posted)
    attention = cli.Attention(run=rig.git)
    attention.bind(rig.gh())
    for reason in ("switched", "weekly_clean"):
        posted.clear()
        attention.resolve(reason)
        patched = [p for p in posted if p[0] == "PATCH"]
        assert patched == [
            ("PATCH", f"{ISSUES}/9", {"state": "closed", "state_reason": "completed"})
        ]


def test_resolve_ignores_other_reasons_and_a_missing_issue(rig: WeeklyRig) -> None:
    posted: list[tuple[str, str, Any]] = []
    rig.transport.handler = _issue_handler(True, posted)
    attention = cli.Attention(run=rig.git)
    attention.bind(rig.gh())
    attention.resolve("something_else")
    assert posted == []
    rig.transport.handler = _issue_handler(False, posted)
    attention.resolve("switched")
    assert not [p for p in posted if p[0] == "PATCH"]


def test_every_code_the_modules_send_has_a_notice() -> None:
    src = ORCH_ROOT / "src" / "orchestrator" / "eval" / "autobump"
    found: set[str] = set()
    literal = re.compile(r"""notify\(\s*(?:env,\s*)?["']([a-z_]+)["']""")
    constant = re.compile(r"""^[A-Z_]*REASON\s*=\s*["']([a-z_]+)["']""", re.MULTILINE)
    for path in src.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        found.update(literal.findall(text))
        found.update(constant.findall(text))
    found -= {"weekly_clean", "switched"}  # resolve codes, not notify codes
    assert found, "the scan found nothing, so it proves nothing"
    assert found <= set(pt.NOTICE_CODES), sorted(found - set(pt.NOTICE_CODES))
    assert set(PAUSE_REASON_CODES) <= set(pt.NOTICE_CODES)


def test_notices_hold_no_private_text() -> None:
    forbidden = re.compile(r"/Users/|/home/|\.local\b|localhost|ghp_|github_pat_|Claude|\u2014")
    for reason in [*pt.NOTICE_CODES, "unknown"]:
        text = pt.render_notice(reason)
        assert not forbidden.search(text), text
        assert text.endswith("\n")


# --- production construction ------------------------------------------------------------------


def _data_dir(root: Path, recommended: str) -> Path:
    """A data dir holding a comparison file that recommends `recommended`."""
    path = root / "comparison" / "v1"
    path.mkdir(parents=True)
    (path / "comparison.json").write_text(json.dumps({"recommended": recommended, "rows": []}))
    return root


def test_the_production_runtime_lives_under_the_user_state_area(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    monkeypatch.setenv("SOTTO_EVAL_DATA_DIR", str(_data_dir(tmp_path / "data", "m-data:1")))
    rt = cli.build_runtime({})
    env = rt.env
    assert env.state_dir == home / ".local" / "state" / "sotto-autobump"
    assert env.lock_path == env.state_dir / "run.lock"
    assert env.link_path == home / ".local" / "ollama"
    assert rt.repo_dir == env.state_dir / "clone"
    assert not env.state_dir.exists()  # nothing is created by construction
    assert env.recommended_model() == "m-data:1"  # the data-dir override, not the source tree


def test_the_engine_address_follows_the_live_agent_plist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import plistlib

    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    agents = home / "Library" / "LaunchAgents"
    agents.mkdir(parents=True)
    label = rig_label = "com.doyled-it.sotto.ollama"
    (agents / f"{label}.plist").write_bytes(
        plistlib.dumps({"EnvironmentVariables": {"OLLAMA_HOST": "127.0.0.1:12345"}})
    )
    assert rig_label
    assert cli.engine_url(home) == "http://127.0.0.1:12345"
    (agents / f"{label}.plist").write_bytes(
        plistlib.dumps({"EnvironmentVariables": {"OLLAMA_HOST": "http://example.invalid:1"}})
    )
    assert cli.engine_url(home) == cli.OLLAMA_URL  # a non-loopback host is ignored
    (agents / f"{label}.plist").write_bytes(
        plistlib.dumps({"EnvironmentVariables": {"OLLAMA_HOST": "[::1]:11434"}})
    )
    assert cli.engine_url(home) == "http://[::1]:11434"
    OllamaClient(cli.engine_url(home), UrllibHttp())  # a valid loopback address, no ValueError
    assert cli.engine_url(tmp_path / "nobody") == cli.OLLAMA_URL


def test_recommended_model_comes_from_origin_main_then_the_data_dir_then_the_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    clone = tmp_path / "clone"
    (clone / ".git").mkdir(parents=True)
    shown = json.dumps({"recommended": "m-clone:2", "rows": []})

    def run(argv: Sequence[str], cwd: Path | None = None, **_k: Any) -> RunResult:
        assert argv[:2] == ["git", "show"] and argv[2].startswith("origin/main:")
        return RunResult(0, shown)

    monkeypatch.setenv("SOTTO_EVAL_DATA_DIR", str(_data_dir(tmp_path / "data", "m-data:1")))
    assert cli.recommended_from(clone, run) == "m-clone:2"
    # No readable clone data: the packaged data dir answers.
    assert cli.recommended_from(clone, lambda *a, **k: RunResult(128, "")) == "m-data:1"
    assert cli.recommended_from(tmp_path / "no-clone", run) == "m-data:1"
    # Nothing readable anywhere: the documented default, with one fixed log line.
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("SOTTO_EVAL_DATA_DIR", str(empty))
    with caplog.at_level("WARNING"):
        got = cli.recommended_from(tmp_path / "no-clone", run)
    assert got == recommended_tag(None)
    assert any("default recommended model" in r.getMessage() for r in caplog.records)


def test_config_is_read_from_origin_main_after_a_fetch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    cfg_text = (ORCH_ROOT / "eval" / "autobump" / "config.json").read_text(encoding="utf-8")
    packaged = tmp_path / "data" / "autobump"
    packaged.mkdir(parents=True)
    (packaged / "config.json").write_text(cfg_text.replace('"enabled": true', '"enabled": false'))
    monkeypatch.setenv("SOTTO_EVAL_DATA_DIR", str(tmp_path / "data"))
    clone = tmp_path / "clone"
    (clone / ".git").mkdir(parents=True)
    calls: list[list[str]] = []

    def run(argv: Sequence[str], cwd: Path | None = None, **_k: Any) -> RunResult:
        calls.append(list(argv))
        return RunResult(0, cfg_text if argv[1] == "show" else "")

    assert cli.load_config_from(clone, run).enabled is True
    assert [c[1] for c in calls] == ["fetch", "show"]
    # No clone, or origin/main unreadable: the packaged copy.
    assert cli.load_config_from(tmp_path / "none", run).enabled is False
    with caplog.at_level("WARNING"):
        assert cli.load_config_from(clone, lambda *a, **k: RunResult(1, "")).enabled is False
    assert any("could not be fetched" in r.getMessage() for r in caplog.records)


def test_ensure_clone_clones_once_with_a_safe_command(tmp_path: Path) -> None:
    calls: list[tuple[list[str], dict[str, str] | None]] = []

    def run(
        argv: Sequence[str],
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
        input: str | None = None,
    ) -> RunResult:
        calls.append((list(argv), None if env is None else dict(env)))
        (tmp_path / "clone" / ".git").mkdir(parents=True, exist_ok=True)
        return RunResult(0, "")

    remote = "https://github.com/hey-sotto/sotto.git"
    assert cli.ensure_clone(run, tmp_path / "clone", remote) is True
    argv, env = calls[0]
    assert argv == ["git", "clone", "--quiet", "--", remote, str(tmp_path / "clone")]
    assert env is not None and env["GIT_TERMINAL_PROMPT"] == "0"
    assert cli.ensure_clone(run, tmp_path / "clone", remote) is True
    assert len(calls) == 1


@pytest.mark.parametrize(
    "remote",
    [
        "",
        "--upload-pack=touch /tmp/x",
        "-c",
        "https://example.invalid/x.git",
        "https://github.com/someone-else/sotto.git",
        "https://user:pw@github.com/hey-sotto/sotto.git",
        "http://github.com/hey-sotto/sotto.git",
        "/tmp/some/local/path",
    ],
)
def test_ensure_clone_refuses_any_remote_but_the_project(
    tmp_path: Path, remote: str, capsys: pytest.CaptureFixture[str]
) -> None:
    def run(*a: Any, **k: Any) -> RunResult:
        raise AssertionError("git must not run")

    assert cli.ensure_clone(run, tmp_path / "clone", remote) is False
    seen = capsys.readouterr()
    assert ("pw" not in seen.out + seen.err and remote not in seen.out + seen.err) or not remote


def test_ensure_clone_reports_a_failed_clone(tmp_path: Path) -> None:
    def run(*a: Any, **k: Any) -> RunResult:
        return RunResult(128, "fatal")

    assert cli.ensure_clone(run, tmp_path / "clone", "https://github.com/hey-sotto/sotto") is False


def test_ollama_releases_are_read_anonymously() -> None:
    seen: list[tuple[str, str, Mapping[str, str]]] = []

    class Transport:
        def request(
            self, method: str, url: str, headers: Mapping[str, str], body: bytes | None
        ) -> RawResponse:
            seen.append((method, url, headers))
            return RawResponse(200, {}, json.dumps([{"tag_name": "v0.41.2"}]).encode())

    assert cli.ollama_releases(Transport())() == [{"tag_name": "v0.41.2"}]
    method, url, headers = seen[0]
    assert (method, url) == (
        "GET",
        "https://api.github.com/repos/ollama/ollama/releases?per_page=50",
    )
    assert "Authorization" not in headers


def test_ollama_releases_reject_an_error_or_a_non_list() -> None:
    class Transport:
        def __init__(self, status: int, body: bytes) -> None:
            self.status, self.body = status, body

        def request(self, *a: Any) -> RawResponse:
            return RawResponse(self.status, {}, self.body)

    with pytest.raises(GitHubError):
        cli.ollama_releases(Transport(500, b"[]"))()
    with pytest.raises(GitHubError):
        cli.ollama_releases(Transport(200, b"{}"))()


# --- logging and packaging --------------------------------------------------------------------


def test_nothing_the_command_prints_holds_the_token_or_a_home_path(
    rig: WeeklyRig,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(cli, "run_weekly", lambda **kw: WeeklyResult("pr_opened", NEW))
    assert cli.main(["run"], runtime=runtime(rig)) == 0
    seen = capsys.readouterr()
    text = seen.out + seen.err
    assert TOKEN_VALUE not in text and str(tmp_path) not in text
    assert "pr_opened" in text


def test_the_command_is_registered_in_pyproject() -> None:
    data = tomllib.loads((ORCH_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert data["project"]["scripts"]["sotto-autobump"] == "orchestrator.eval.autobump.cli:main"
    assert pt.CLI == "sotto-autobump"


def test_the_env_example_names_the_installed_command() -> None:
    text = (REPO_ROOT / "deploy" / "mac-mini" / "sotto-mini.env.example").read_text()
    found = re.search(r"^AUTOBUMP_BIN=(.+)$", text, flags=re.MULTILINE)
    assert found and found.group(1) == "/Users/<you>/.local/bin/sotto-autobump"
