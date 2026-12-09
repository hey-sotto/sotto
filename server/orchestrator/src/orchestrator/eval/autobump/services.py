# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

"""Service clients and memory sampling for the autobump window (#53).

`Launchctl` builds `launchctl` argv for the per-user `gui/<uid>` domain and runs it only through
an injected `Runner`. `OllamaClient` reads the local engine over loopback HTTP. `MemorySampler`
reads the candidate process tree's physical footprint (the figure Activity Monitor shows), with
`ps` RSS as a recorded fallback, and swap growth over the first sample.
"""

from __future__ import annotations

import json
import plistlib
import re
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from orchestrator.eval.autobump.runner import Runner

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_UNITS = {"B": 1, "KB": 1024, "MB": 1024**2, "GB": 1024**3, "TB": 1024**4}
_FOOTPRINT_RE = re.compile(r"Footprint:\s*([\d.]+)\s*(B|KB|MB|GB|TB)\b")
_SWAP_USED_RE = re.compile(r"\bused\s*=\s*([\d.]+)\s*([KMGT])?")
_SWAP_UNITS = {None: 1, "K": 1024, "M": 1024**2, "G": 1024**3, "T": 1024**4}


class Http(Protocol):
    """A minimal JSON GET client."""

    def get_json(self, url: str, timeout: float) -> dict:
        """Fetch a URL and decode the JSON object it returns.

        Arguments:
            url: The address to read.
            timeout: Seconds to wait.

        Returns:
            The decoded object.
        """
        ...


class UrllibHttp:
    """The production `Http`: urllib, loopback hosts only."""

    def get_json(self, url: str, timeout: float) -> dict:
        """Fetch a loopback URL; see `Http.get_json`.

        Arguments:
            url: An http URL whose host is 127.0.0.1, localhost or ::1.
            timeout: Seconds to wait.

        Returns:
            The decoded JSON object.

        Raises:
            ValueError: When the URL is not plain http to a loopback host.
        """
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != "http" or parts.hostname not in _LOOPBACK_HOSTS:
            raise ValueError("only loopback http URLs are allowed")
        with urllib.request.urlopen(url, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))


class Launchctl:
    """Build and run `launchctl` commands for the `gui/<uid>` domain.

    Arguments:
        run: The command runner (nothing else is executed).
        uid: The user id whose per-user launchd domain is addressed.
        agents_dir: Where agent plists live; defaults to `~/Library/LaunchAgents`.
    """

    def __init__(self, run: Runner, uid: int, agents_dir: Path | None = None) -> None:
        self._run = run
        self._domain = f"gui/{uid}"
        self._agents_dir = agents_dir

    def _plist(self, label: str) -> Path:
        base = self._agents_dir or Path.home() / "Library" / "LaunchAgents"
        return base / f"{label}.plist"

    def _do(self, verb: str, *args: str) -> None:
        result = self._run(["launchctl", verb, *args])
        if result.returncode != 0:
            raise RuntimeError(
                f"launchctl {verb} failed ({result.returncode}): {result.output[:200]}"
            )

    def stop(self, label: str) -> None:
        """Unload an agent (`bootout`) so it stops and is not restarted."""
        self._do("bootout", f"{self._domain}/{label}")

    def start(self, label: str) -> None:
        """Load an agent from its plist (`bootstrap`)."""
        self._do("bootstrap", self._domain, str(self._plist(label)))

    def kickstart(self, label: str) -> None:
        """Restart a loaded agent (`kickstart -k`)."""
        self._do("kickstart", "-k", f"{self._domain}/{label}")

    def submit_candidate(self, label: str, binary: str, env: dict[str, str]) -> None:
        """Start the candidate engine as a transient job (`submit`).

        The environment is passed through `/usr/bin/env`, since `submit` has no environment option.

        Arguments:
            label: The job label.
            binary: The candidate `ollama` executable.
            env: Variables to set for the job.
        """
        pairs = [f"{key}={value}" for key, value in env.items()]
        self._do("submit", "-l", label, "--", "/usr/bin/env", *pairs, binary, "serve")

    def remove(self, label: str) -> None:
        """Remove a transient job (`remove`)."""
        self._do("remove", label)

    def is_loaded(self, label: str) -> bool:
        """Report whether launchd knows the job (`print` succeeds)."""
        return self._run(["launchctl", "print", f"{self._domain}/{label}"]).returncode == 0

    def list_labels(self) -> list[str]:
        """List the loaded job labels from `launchctl list` (the third column, exactly)."""
        result = self._run(["launchctl", "list"])
        if result.returncode != 0:
            raise RuntimeError(f"launchctl list failed ({result.returncode})")
        labels = []
        for line in result.output.splitlines()[1:]:
            columns = line.split("\t")
            if len(columns) == 3 and columns[2].strip():
                labels.append(columns[2].strip())
        return labels


class OllamaClient:
    """Read the local Ollama engine.

    Arguments:
        base_url: The engine address, for example `http://127.0.0.1:11434`.
        http: The JSON client.
    """

    def __init__(self, base_url: str, http: Http, timeout: float = 10.0) -> None:
        self._base = base_url.rstrip("/")
        self._http = http
        self._timeout = timeout

    def version(self) -> str:
        """Return the engine version from `/api/version`."""
        return str(self._http.get_json(f"{self._base}/api/version", self._timeout)["version"])

    def resident_models(self) -> list[str]:
        """Return the names of the models loaded now, from `/api/ps`."""
        data = self._http.get_json(f"{self._base}/api/ps", self._timeout)
        return [str(m.get("name") or m.get("model")) for m in data.get("models", [])]

    def ready(self, model: str) -> bool:
        """Report whether a model is resident."""
        return model in self.resident_models()


def live_env_from_plist(path: Path) -> dict[str, str]:
    """Read the environment a launchd agent plist sets.

    Arguments:
        path: The plist file.

    Returns:
        The `EnvironmentVariables` entries whose values are strings (others are dropped).
    """
    data = plistlib.loads(path.read_bytes())
    env = data.get("EnvironmentVariables", {})
    return {k: v for k, v in env.items() if isinstance(k, str) and isinstance(v, str)}


def parse_footprint(output: str) -> int | None:
    """Parse the physical footprint from `footprint -p <pid>` output.

    Arguments:
        output: The command's text.

    Returns:
        The footprint in bytes, or None when no footprint line is present.
    """
    match = _FOOTPRINT_RE.search(output)
    if match is None:
        return None
    return int(float(match.group(1)) * _UNITS[match.group(2)])


def parse_ps_rss(output: str) -> int | None:
    """Parse `ps -o rss= -p <pid>` output (kilobytes).

    Arguments:
        output: The command's text.

    Returns:
        The resident size in bytes, or None when it is not a single number.
    """
    text = output.strip()
    return int(text) * 1024 if text.isdigit() else None


def parse_swap_used(output: str) -> int:
    """Parse the used figure from `sysctl vm.swapusage`.

    Arguments:
        output: The command's text.

    Returns:
        Bytes of swap in use, or 0 when the text has no used figure.
    """
    match = _SWAP_USED_RE.search(output)
    if match is None:
        return 0
    return int(float(match.group(1)) * _SWAP_UNITS[match.group(2)])


@dataclass(frozen=True)
class Sample:
    """One memory reading.

    Arguments:
        footprint_bytes: The summed footprint (or RSS) of the sampled processes.
        swap_used_bytes: Swap in use at this reading.
        swap_growth_bytes: Swap in use minus the first reading's value (never below zero).
        source: `footprint` or `ps_rss`.
    """

    footprint_bytes: int
    swap_used_bytes: int
    swap_growth_bytes: int
    source: str


class MemorySampler:
    """Sample the candidate process tree's memory and swap.

    One sampler covers one model's suite: swap growth is measured from its first sample.

    Arguments:
        run: The command runner.
    """

    def __init__(self, run: Runner) -> None:
        self._run = run
        self._swap_start: int | None = None
        self._peak = 0
        self._swap_growth = 0
        self._fallback_used = False
        self._any = False

    def _read_pid(self, pid: int) -> tuple[int, str] | None:
        fp = parse_footprint(self._run(["footprint", "-p", str(pid)]).output)
        if fp is not None:
            return fp, "footprint"
        rss = parse_ps_rss(self._run(["ps", "-o", "rss=", "-p", str(pid)]).output)
        return (rss, "ps_rss") if rss is not None else None

    def sample(self, tree_pids: list[int]) -> Sample:
        """Take one reading of the process tree and of swap.

        Arguments:
            tree_pids: The server and runner process ids. An exited pid is skipped.

        Returns:
            The reading. If any pid needed the RSS fallback, the sample's source is `ps_rss`.
        """
        total = 0
        source = "footprint"
        for pid in tree_pids:
            read = self._read_pid(pid)
            if read is None:
                continue
            total += read[0]
            if read[1] == "ps_rss":
                source = "ps_rss"
        swap = parse_swap_used(self._run(["sysctl", "vm.swapusage"]).output)
        if self._swap_start is None:
            self._swap_start = swap
        growth = max(0, swap - self._swap_start)
        self._peak = max(self._peak, total)
        self._swap_growth = max(self._swap_growth, growth)
        self._any = True
        self._fallback_used = self._fallback_used or source == "ps_rss"
        return Sample(total, swap, growth, source)

    @property
    def peak(self) -> int:
        """The largest footprint seen, in bytes."""
        return self._peak

    @property
    def swap_growth(self) -> int:
        """The largest swap growth over the first sample, in bytes."""
        return self._swap_growth

    @property
    def source(self) -> str:
        """`footprint`, `ps_rss` when any sample fell back, or `none` before a sample."""
        if not self._any:
            return "none"
        return "ps_rss" if self._fallback_used else "footprint"
