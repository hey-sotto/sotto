# Self-hosted CI runners

**Never register a runner to the public repository.** Fork pull requests could run code on the
home machine. Register only to `hey-sotto/sotto-ops`, which is private.

Pull-request CI (`.github/workflows/ci.yml` and the other PR workflows) runs on
GitHub-hosted runners (`ubuntu-latest`, `macos-15-intel`) and never reads a runner
variable. No workflow in this repository names a self-hosted runner. This pool serves only
the post-merge tier (the GPU suite and the signed release), which lives in the private
sotto-ops repo, so register runners by the labels that repo's workflows ask for. Two
checks are required to merge to `main`: the aggregate **`CI gate`** and
**`CLAUDE.md updated`**.

There are two kinds of runner, because one machine image cannot serve both.

## Linux gates (containerized)

The Linux runner for the sotto-ops post-merge jobs runs in a `myoung34/github-runner`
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
TOKEN=$(gh api -X POST repos/hey-sotto/sotto-ops/actions/runners/registration-token -q .token)
docker run -d --name sotto-ci-mini --network host --restart unless-stopped \
  -e REPO_URL=https://github.com/hey-sotto/sotto-ops -e RUNNER_SCOPE=repo -e RUNNER_NAME=sotto-ci-mini \
  -e LABELS=sotto-ci -e RUNNER_WORKDIR=/tmp/runner/work -e RUNNER_TOKEN="$TOKEN" \
  -e CONFIGURED_ACTIONS_RUNNER_FILES_DIR=/runner-data -e DISABLE_AUTOMATIC_DEREGISTRATION=true \
  -v sotto-ci-mini-data:/runner-data -v /var/run/docker.sock:/var/run/docker.sock \
  sotto-ci-linux-runner:noble
```

Removing it for good takes both `docker rm -f sotto-ci-mini` and deleting the runner under the
repo's Settings, Actions, Runners, since automatic deregistration is off.

### Running a second Linux runner

Linux jobs are safe to run concurrently, so a second runner on the same Mac mini
roughly doubles throughput. It is the same image and the same flags with a new name,
its own data volume, and its own work directory:

```bash
TOKEN=$(gh api -X POST repos/hey-sotto/sotto-ops/actions/runners/registration-token -q .token)
docker run -d --name sotto-ci-mini-2 --network host --restart unless-stopped \
  -e REPO_URL=https://github.com/hey-sotto/sotto-ops -e RUNNER_SCOPE=repo -e RUNNER_NAME=sotto-ci-mini-2 \
  -e LABELS=sotto-ci -e RUNNER_WORKDIR=/tmp/runner-2/work -e RUNNER_TOKEN="$TOKEN" \
  -e CONFIGURED_ACTIONS_RUNNER_FILES_DIR=/runner-data -e DISABLE_AUTOMATIC_DEREGISTRATION=true \
  -v sotto-ci-mini-2-data:/runner-data -v /var/run/docker.sock:/var/run/docker.sock \
  sotto-ci-linux-runner:noble
```

Do not reuse `sotto-ci-mini-data`: that volume holds the first runner's registration, and
two runners sharing one registration fight over the same runner identity. The distinct
`RUNNER_WORKDIR` keeps the two checkouts apart, which matters because a job that mounts the
workspace into a sibling container resolves the path on the shared Docker host. Both
runners carry the `sotto-ci` label; GitHub hands each
queued job to whichever is idle. Remove it with `docker rm -f sotto-ci-mini-2` and by
deleting the runner under Settings, Actions, Runners.

### Every Linux job must be safe to run concurrently

Both runners are containers on **one Docker daemon** with `--network host`, so they share
that daemon's containers, networks, volumes, image tags, compose projects, and every host
port. A job that claims any of those by a fixed name works on one runner and fails (or, worse,
tests the other run's image) as soon as two overlap, and it reads like a flake. The rules for
any job that runs on this pool:

- **No fixed host ports.** Publish the container port only (`ports: - 5432` on a `services:`
  container, `docker run -p 8000`) and read the mapping back (`${{ job.services.postgres.ports['5432'] }}`,
  `docker port`). In compose stacks clear the base file's ports with `ports: !reset []` and
  probe from inside the network or with a container healthcheck (`up --wait`).
- **No fixed container names.** Suffix with `${{ github.run_id }}-${{ github.run_attempt }}`.
- **No fixed image tags.** `sotto-*:ci` is `sotto-*:ci-<run_id>-<run_attempt>`, and the job
  removes its own images in an `always()` teardown so the shared daemon's disk does not fill.
- **No default or fixed compose project.** Set `COMPOSE_PROJECT_NAME` to a per-run value so
  containers, networks, and named volumes are per run, and tear down with `down -v`.

`server/orchestrator/tests/test_ci_concurrency.py` scans every workflow for these and fails
the gate on a regression.

### Why `network_mode: host` is mandatory

The Orchestrator Python gate starts a Postgres `services:` container and its
`[postgres]` tests connect to `localhost` on the port the runner mapped for it. This
runner drives the host Docker daemon over the mounted socket (Docker-out-of-Docker), so
that Postgres container is a **sibling** publishing its port to the Docker host, not to the
runner container. On the default bridge network `localhost:<port>` inside the job is
refused and the whole Python gate fails, which reads like a flake but is not.
`network_mode: host` shares the host network namespace so the published port
resolves. If you ever recreate the runner with a raw `docker run`, keep
`--network host` or the Postgres tests will start failing again.

## macOS runner (native)

A Swift or Xcode job cannot run in a Linux container. The Swift gate in this repository runs
on a GitHub-hosted `macos-15-intel` runner, so this section matters only for a post-merge job
in the sotto-ops repo that needs a native macOS host. Register one with the GitHub Actions
runner binary, using the runner registration commands for that repo (Settings, Actions,
Runners, New self-hosted runner), and run it as a launchd service with `./svc.sh install`
and `./svc.sh start`. The `self-hosted`, `macOS`, and `ARM64` labels are added automatically
from the host; add the custom label the sotto-ops workflow asks for.
