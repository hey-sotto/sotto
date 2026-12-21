# Deploy guide

`deploy/` holds the operational kit around sotto: the Mac mini durability scripts, the SearXNG
stack, the self-hosted CI runner image, the sitrep dashboard Worker, and the GPU and relay compose
overlays. The root `CLAUDE.md` still applies, including its rule that CI compose stacks publish no
host ports (read that gotcha before touching any compose file that CI uses).

Each subdirectory has its own `README.md` with the runbook. This file keeps the invariants.

## Mac recognizer (`mac-app/`, not a deploy script)

- The Mac app, not `install.sh`, installs and supervises the recognizer (`com.doyled-it.sotto.recognizer`, loopback 8001), and only after the owner turns on Mac transcription. Do not add it to the mini's plist templates. The model is downloaded by the app (pinned sha256, `RecognizerModel`); never copy it into a deploy kit or a CI cache.
- The bundle ships no PyAV, FFmpeg, libx264 or libx265: `mac-app/scripts/check-recognizer-bundle.sh` fails the package on any of them, on a model file, or on a missing libopus.

## mac-mini (`deploy/mac-mini/`)

- Contents: LaunchAgent templates (`launchd/*.plist.template`) for the orchestrator, the sidecar
  (listen mode), and Ollama; `install.sh` renders and loads them; `render.sh` does the
  substitution; `firewall.sh` is a pf default-deny inbound ruleset (loopback plus one iroh UDP
  port); `backup.sh` and `restore.sh` make an age-encrypted backup of `node.key`, `trust.json`,
  and the store, restorable off the box. Config is `sotto-mini.env` (git-ignored; copy from
  `sotto-mini.env.example`).
- **Agents, not daemons.** Ollama's Metal GPU needs a logged-in GUI session, so the mini
  auto-logs-in. Do not convert these to LaunchDaemons.
- The mini exposes no inbound HTTP. Do not add a reverse proxy or ingress (root gotcha: no public
  attack surface).
- The plist sets `SOTTO_TOOLS_ENABLED` (the orchestrator defaults it off), `OLLAMA_KEEP_ALIVE=-1`
  (Ollama's 5 minute idle unload otherwise cold-loads a 26 to 31B model after a quiet spell), and
  `SOTTO_MODEL_PREFS_FILE` under `@SOTTO_HOME@/config/`. launchd starts agents in `/`, so a
  relative prefs path fails with a read-only filesystem error. The path must be absolute.
- `SOTTO_SEARXNG_URL` is passed through and **omitted from the plist when empty**.
  `render.sh` escapes every substituted value for sed and for XML (XML first, then sed). Keep that
  order when adding a variable.
- The sidecar is a separately built binary (`sidecar/target/release/sotto-sidecar`), while the
  orchestrator follows the main checkout's venv. **Rebuild and restart the sidecar before
  updating the orchestrator**, or the sync acceptor refuses to attach and logs one error.
- The mini's Ollama pin (0.40.21) moves only through the autobump tool, never by hand: a weekly
  agent opens a PR, and the mini switches to the pin only after that PR merges. Do not move it
  without re-measuring Gemma with thinking off: 0.32.14 broke `think: false`
  (ollama/ollama#17823). An `*-mlx` model tag also needs an MLX-capable build (0.30.11 or later).
- **Autobump (`sotto-autobump`, source in `src/orchestrator/eval/autobump/`, data in
  `server/orchestrator/eval/autobump/`).** Three LaunchAgents (`autobump-weekly`, `autobump-tend`,
  `autobump-switch`) load only when `SOTTO_AUTOBUMP=1` is set in `sotto-mini.env`. The live Ollama
  agent must run the engine link, `~/.local/ollama/bin/ollama`. Autobump does not read `OLLAMA_BIN`.
  Only the switcher and `sotto-autobump rollback` repoint the link. The switcher moves it only to a
  version autobump installed and measured, and it rolls back on a failed check.
- **The `paused` file** (`~/.local/state/sotto-autobump/paused`) is the kill switch. While it exists,
  the weekly run, tend and switch all exit at once. It holds one reason code. Clearing it is a
  procedure (runbook 6.5), and some reasons need `sotto-autobump recover` first.
- **The GitHub token lives in the mini's login keychain** and nowhere else: never in a file, a plist,
  an environment variable, an argument, or a log. It is set with `pbpaste | sotto-autobump set-token`.
- **No workflow file runs autobump.** The agents run on the mini, so nothing in `.github/workflows`
  may invoke `sotto-autobump`.
- **The probe reads the orchestrator port and sidecar socket from the live orchestrator agent plist**
  (`probe.resolve_orchestrator_endpoint`), with the process environment and then the install
  defaults as fallbacks. On a Mac the sotto app manages, load the agents with `./install.sh
  --autobump-only`; a plain `./install.sh` replaces the app's orchestrator, sidecar and Ollama agents.
  The app stands back from the Ollama agent while a live autobump lock is held (`mac-app/CLAUDE.md`).
- Logs go to `$SOTTO_HOME/logs/autobump-<weekly|tend|switch>.err.log` (read it first) and the matching
  `.out.log`. Nothing rotates them.
- There is no scratch-link rehearsal. The first supervised `sotto-autobump switch` that moves the pin,
  followed by one `rollback`, is the rehearsal (runbook 6.10).
- The operator steps, token scopes and checklists are in `mac-mini/README.md` section 6. Do not copy
  them here.
- The mini's local config and hand-patched plists are not in the repo. Check the mini's real state
  before assuming a plist here matches it.
- Operator half is human and stays open (#148): `pmset` power settings, auto-login, the backup
  destination, and the first tested restore.

## searxng (`deploy/searxng/`)

- A pinned image (exact tag, never `latest`), published on `127.0.0.1:8888` only. The orchestrator
  and SearXNG must run on the same Mac. Nothing launches the stack yet; start it by hand on the
  mini.
- The Mac app probes `127.0.0.1:8888` at launch and when Settings opens, only while its "Web search
  (SearXNG URL)" setting is empty. A JSON search that returns a `results` array fills the setting;
  a URL the user set is never overwritten. The app never installs or runs SearXNG.
- A hand-added `SOTTO_SEARXNG_URL` in the plist is dropped by the next plist write unless that
  setting holds the same URL. A running orchestrator needs Restart to pick up a new URL.
- The image runs as root and never drops privileges, and root with no capabilities cannot write
  the searxng-owned cache volume. So the compose file runs it as uid 977 with every capability
  dropped. Do not "simplify" to the default user.
- `SEARXNG_SECRET` is read from the git-ignored `searxng.env`. Never commit it.
- `TZ=UTC` is pinned because SearXNG stamps forecast hours in the container's naive local time and
  the orchestrator snippet converts each hour to the place's own zone.
- Three engines: the keyed Mojeek API engine (`engines/mojeekapi.py`, mounted read-only,
  `engine: mojeekapi`), Wikipedia and Open-Meteo. DuckDuckGo, Brave and the scraped Mojeek engine
  are not run: all three block SearXNG as a bot. The Open-Meteo timeout is raised to 6 s because a
  cold lookup through a VPN exit took over 3 s.
- `MOJEEK_API_KEY` comes from `searxng.env` and is read only by the engine's `setup()`. Never put
  it in `settings.yml`, a log or an error message. The API takes it as a URL parameter, so the
  engine sets `raise_for_httperror` false (SearXNG would log the URL) and `settings.yml` pins
  `general.debug: false`. With no key `setup()` still returns `True` and `request()` raises
  `SearxEngineAPIException` before any call, so `mojeekapi` shows in `unresponsive_engines` and a
  general search reads as search unavailable (the class is not suspended). Mojeek keeps queries 90 days, and the plan is pay per request.
- The engine tests load the engine file with the `searx` imports stubbed
  (`server/orchestrator/tests/test_mojeek_engine.py`).
- Query shaping lives in the orchestrator's `SearxngBackend`, not here. It puts `answers` and
  `infoboxes` first, and a weather question queries `engines=openmeteo` with just a bare place
  name (the engine geocodes the whole query, so "weather in Lisbon" finds nothing).

## ci-runners (`deploy/ci-runners/`)

- This pool serves only the post-merge tier (the GPU suite and the signed release), and in the
  public repository it belongs to the sotto-ops repo. Pull-request CI (`ci.yml` and the other
  workflows) runs on GitHub-hosted runners and never reads a runner variable. With no pool runner
  online, a post-merge job queues and looks like a hang.
- **The Linux runner must run with `network_mode: host`.** The Orchestrator gate's `[postgres]`
  tests hit `localhost:5432` on a `services:` sibling container, which on the default bridge is
  refused. That reads like a flake and is not.
- The image is `myoung34/github-runner:ubuntu-noble` (24.04) plus `lsof` (some CI steps probe
  ports with it). **Pin noble, not `:latest`**: `:latest` is a focal (20.04) base where
  `actions/setup-python` cannot provision Python 3.13 on arm64, so any `setup-python` job routed
  to it fails. Bring the runner up with `--build` so the Dockerfile's extras are present.
- There are two Linux runners (`sotto-ci-mini` and `sotto-ci-mini-2`) as containers on **one
  Docker daemon**, sharing its containers, networks, volumes, image tags, compose projects, and
  host ports. Any Linux job must be safe to run twice at once: no fixed ports, names, tags, or
  compose projects. The root gotcha has the full rule and `server/orchestrator/tests/test_ci_concurrency.py` enforces
  it.
- `sotto-ci-mini` registered with a one-hour registration token, not a stored PAT. Its
  registration lives in the `sotto-ci-mini-data` volume, so a restart needs no token (see the
  runner README).
- The Swift gate runs on a hosted `macos-15-intel` runner (a Linux container has no Xcode). The
  Android gate runs on `ubuntu-latest` and passes `packages: platform-tools` to
  `android-actions/setup-android`, because the action's default also asks for a legacy `tools`
  package the SDK repository no longer serves.
- The release job is separate and is not in this repo: it is `release.yml` in the private
  `sotto-ops` repo. Its build jobs run only on the macOS runner labeled `sotto-release`
  (registered to that repo, run as a dedicated macOS user) which holds the signing material
  (see `mac-app/CLAUDE.md`); its `resolve` and `publish` jobs run on hosted runners. Never move
  that material into GitHub secrets.
- The relay gate uses `compose.relay-ci.yml` (clears the `3340:3340` mapping) and waits with
  `docker compose up --wait` on the container's own `/healthz`. Do not revert to a host-side
  `curl localhost:3340` probe: it flaked on IPv6 and DNAT quirks while the relay was healthy.

## sitrep (`deploy/sitrep/`)

- A Cloudflare Worker at https://sitrep.doyled-it.com that renders the backlog, engine state, and
  runner fleet from the GitHub API on each refresh. `.claude/sitrep/sitrep.sh` is the local twin
  that writes the same dashboard to a file; change both together.
- It cannot live on `sotto.doyled-it.com`: that is GitHub Pages, which is public. It sits behind
  Cloudflare Access with the GitHub token as a Worker secret, and the Worker **verifies the Access
  JWT itself** (`src/access.ts`) rather than trusting the route.
- **It fails closed.** With `ACCESS_TEAM` or `ACCESS_AUD` unset, every request gets a data-free
  403. Do not add an unauthenticated path.
- Milestone buckets mirror `automation/next_issue.py`. If you change what ready or blocked means
  there, change it in both.
- Auto-deploy: `.github/workflows/deploy-sitrep.yml` runs `wrangler deploy` on any push to `main`
  under `deploy/sitrep/**`, using the `CLOUDFLARE_API_TOKEN` secret (an "Edit Cloudflare Workers"
  token) and three repository variables: `CLOUDFLARE_ACCOUNT_ID`, `SITREP_ACCESS_TEAM`,
  `SITREP_ACCESS_AUD`. None of those ids is tracked; `wrangler.jsonc` has no `account_id` and a
  test fails if one returns. The job fails loudly when any is unset. If a merge does not update
  the live page, check that the secret and variables exist and the token has not expired.
- Keep the hostname one level deep. Cloudflare's free Universal SSL covers `doyled-it.com` and
  `*.doyled-it.com`, not `sitrep.sotto.doyled-it.com`, which fails the TLS handshake.
- The stylesheet is a TS string module (`src/styles.ts`), not a `.css` import: Wrangler applies no
  CSS loader, so an import silently yields an empty `<style>`.
- Per-PR CI dots read the **Actions** API (`/actions/runs?head_sha=`), not the Checks API.
  "Checks" is a GitHub-App-only permission a fine-grained PAT cannot hold.
- The header mark and favicon are inline constants in `src/render.ts`, kept in sync with `brand/`.

## Other files

- `compose.linux-nvidia.yml`: the all-in-container GPU path for Linux with NVIDIA. On macOS,
  Docker cannot reach the Apple GPU, so the model engine runs natively and only non-GPU services
  are containerized.
- `ci/`: the Dockerfile and stand-in service used by the CI compose golden path.

## Keeping this file current

Edit this file in the same PR as the code it describes. Replace stale lines instead of appending
new ones. Record current behavior and traps, not history. Keep it under 400 lines.
