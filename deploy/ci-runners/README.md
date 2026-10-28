# Self-hosted CI runners

Sotto's CI (`.github/workflows/ci.yml`) runs on self-hosted runners, selected by
the repo variables `CI_RUNNER_LINUX` (`["self-hosted","Linux","sotto-ci"]`) and
`CI_RUNNER_MACOS` (`["self-hosted","macOS","ARM64"]`). If no runner carries the
required labels, a PR's jobs sit queued and look like a hang. Two checks are
required to merge to `main`: the aggregate **`CI gate`** (which only passes when
every triggered component gate passed or was skipped) and **`CLAUDE.md updated`**.

There are two kinds of runner, because one machine image cannot serve both.

## Linux gates (containerized)

The Linux component gates (Orchestrator Python, Rust sidecar, the aggregate
`CI gate`, `CLAUDE.md updated`, and the rest) run in a `myoung34/github-runner`
container defined in [`compose.yml`](compose.yml).

```bash
cp deploy/ci-runners/runner.env.example deploy/ci-runners/runner.env
# edit runner.env: set ACCESS_TOKEN to a repo-scoped PAT
docker compose --env-file deploy/ci-runners/runner.env -f deploy/ci-runners/compose.yml up -d --build
docker compose -f deploy/ci-runners/compose.yml down   # to stop
docker logs -f sotto-ci-laptop                          # to watch
```

### Registering without a stored PAT

The compose file wants a long-lived PAT in `runner.env`. The image can instead register once
with a short-lived registration token and keep its registration in a volume, so no secret is
written to disk and a restart reuses the registration. This is how `sotto-ci-mini` runs on the
Mac mini:

```bash
docker build -t sotto-ci-linux-runner:noble deploy/ci-runners
TOKEN=$(gh api -X POST repos/doyled-it/sotto/actions/runners/registration-token -q .token)
docker run -d --name sotto-ci-mini --network host --restart unless-stopped \
  -e REPO_URL=https://github.com/doyled-it/sotto -e RUNNER_SCOPE=repo -e RUNNER_NAME=sotto-ci-mini \
  -e LABELS=sotto-ci -e RUNNER_WORKDIR=/tmp/runner/work -e RUNNER_TOKEN="$TOKEN" \
  -e CONFIGURED_ACTIONS_RUNNER_FILES_DIR=/runner-data -e DISABLE_AUTOMATIC_DEREGISTRATION=true \
  -v sotto-ci-mini-data:/runner-data -v /var/run/docker.sock:/var/run/docker.sock \
  sotto-ci-linux-runner:noble
```

Removing it for good takes both `docker rm -f sotto-ci-mini` and deleting the runner under the
repo's Settings, Actions, Runners, since automatic deregistration is off.

### Why `network_mode: host` is mandatory

The Orchestrator Python gate starts a Postgres `services:` container and its
`[postgres]` tests connect to `localhost:5432`. This runner drives the host Docker
daemon over the mounted socket (Docker-out-of-Docker), so that Postgres container
is a **sibling** publishing its port to the Docker host, not to the runner
container. On the default bridge network `localhost:5432` inside the job is
refused and the whole Python gate fails, which reads like a flake but is not.
`network_mode: host` shares the host network namespace so the published port
resolves. If you ever recreate the runner with a raw `docker run`, keep
`--network host` or the Postgres tests will start failing again.

## macOS gate (native)

The `Mac app (Swift)` gate needs Xcode and the Swift toolchain, so it cannot run
in a Linux container. Register a **native** macOS runner with the GitHub Actions
runner binary:

```bash
mkdir -p ~/actions-runner-macos && cd ~/actions-runner-macos
# download actions-runner-osx-arm64-<version>.tar.gz from
# https://github.com/actions/runner/releases and extract it here, then:
TOKEN=$(gh api -X POST repos/doyled-it/sotto/actions/runners/registration-token -q .token)
./config.sh --url https://github.com/doyled-it/sotto --token "$TOKEN" \
  --name sotto-ci-laptop-macos --labels sotto-ci --unattended --replace
```

Run it as a launchd service so it survives a login (rather than `./run.sh` in a
terminal):

```bash
./svc.sh install        # creates the LaunchAgent
./svc.sh start          # start now
./svc.sh status         # check
./svc.sh stop           # stop
./svc.sh uninstall      # remove the service
```

The `self-hosted`, `macOS`, and `ARM64` labels are added automatically from the
host, so the single `sotto-ci` custom label above is enough to satisfy
`CI_RUNNER_MACOS`.
