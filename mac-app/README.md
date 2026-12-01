# SOTTO macOS supervisor

A SwiftUI menu-bar app that makes the Mac mini a one-click appliance. It launches and
supervises the required fleet (the native model engine Ollama on Metal, the
orchestrator, and the iroh transport sidecar), with the Mac speech services (Kokoro,
whisper) as opt-in extras. One `.dmg`, open, done. This is the best-experience path on
Apple Silicon.

This directory now holds the buildable Swift package skeleton. The supervisor and
voice features grow inside it; the full appliance experience is roadmap Phase 5.

## Package layout

A single SwiftPM package (`SottoMacApp`) with one app executable, three libraries, a
packaging helper executable, and their test targets:

- `SottoMenuBar` (executable): the SwiftUI app shell. A regular Dock app with the
  three-column workspace window plus a `MenuBarExtra` companion over the supervised
  services.
- `TransportClient` (library): a placeholder control client for the iroh sidecar's
  local socket. It carries the socket path and protocol constants from
  [`../docs/specs/transport.md`](../docs/specs/transport.md); the socket I/O lands
  with the sidecar wiring.
- `Supervisor` (library): the process manager for the Mac's native services (Ollama,
  Parakeet, Kokoro, the orchestrator, the sidecar). Each service carries a real
  readiness check rather than bare liveness (an HTTP endpoint, or the sidecar's
  control-socket `status`), and each running process is sampled for CPU, resident
  memory, and uptime through `proc_pid_rusage`, alongside the restart count the
  supervisor already tracked.
- `Packaging` (library): the app-bundle manifest and the app icon. `SottoIdentity`
  single-sources the bundle identity (bundle id, names, icon name, menu-bar-agent flag,
  macOS floor) that the distributable `.app` carries, and `BundleManifest` renders it to
  an `Info.plist`, so the identity, the copied binary name, and `CFBundleExecutable`
  cannot drift. `AppIcon.swift` draws the icon (see "App icon" below).
- `Updater` (library): the signed self-update mechanism. Reads a Sparkle-shaped appcast,
  picks the newest release this Mac can run, verifies the download's Ed25519 signature
  against the key stamped into the bundle, and swaps the app in place. See "Updates"
  below.
- `sotto-package` (executable): a build-time CLI that renders the `Info.plist`, the
  `.iconset`, and a release appcast, signs a release, and reports the bundle, executable,
  and icon names for the packaging script. It is not shipped inside the app.

## Build settings

- Swift tools version: `5.9` (declared in `Package.swift`).
- Minimum deployment target: macOS 14 (Sonoma). `MenuBarExtra` needs macOS 13+; 14 is
  the floor this package builds and tests against.
- App bundle identifier: `com.doyled-it.sotto.macapp` (used when the executable is
  wrapped in an app bundle for distribution; the SwiftPM build itself needs no bundle).

## Build and test

```bash
cd mac-app
swift build
swiftformat --lint . && swiftlint && swift test
```

CI runs this gate on a macOS runner (see `../.github/workflows/ci.yml`).

## Packaging a distributable bundle

`scripts/package.sh` (or `make package`) turns a release build into a distributable
`.app` and `.dmg` under `dist/` (git-ignored):

```bash
cd mac-app
make package
# -> dist/Sotto.app          the menu-bar app bundle
# -> dist/Sotto-<version>.dmg a compressed disk image of it
```

`package.sh` has two phases, so a dependency build step (a Gradle plugin, a cargo `build.rs`, a
uv or PyInstaller hook, a Swift package plugin) never runs beside signing material:

| Command | What it does |
|---|---|
| `package.sh build` | Compiles and assembles the unsigned app into `dist/unsigned/Sotto-unsigned.tar` and writes `dist/unsigned/build-manifest.txt` (the tar's sha256, then one `macho <sha256> <path>` line per Mach-O file). Exits non-zero when any `SOTTO_CODESIGN_*`, `SOTTO_NOTARY_*`, `SOTTO_SIGN_*`, `SOTTO_ANDROID_KEY*`, `SOTTO_RELEASE_ENV` or `SIGN_KEYCHAIN` variable is set, so no dependency hook inherits one. |
| `package.sh sign --input <tar> --sha256 <hex> [--manifest <file>]` | Copies the tar into a private folder, then hashes only the copy (non-zero exit on a mismatch, before anything is unpacked). It lists the archive, refuses absolute or `..` entries, symlinks, hard links, devices, fifos and setuid modes, unpacks without owners or metadata, and checks the tree again. It then runs only codesign, the orchestrator signing and verification, hdiutil, notarytool, stapler, spctl and shasum, found by absolute system path with `PATH=/usr/bin:/bin:/usr/sbin:/sbin` and all other variables dropped. Runs no swift, cargo, uv, pip, python, gradle or npm. `--manifest` is a cross-check: its first line must be the verified hash and its Mach-O lines must match the unpacked tree exactly. Relative paths resolve against the caller's directory. |
| `package.sh` | Build, then sign the tar just made; the build child has every signing variable removed. This is `make package`. |

The two-user split is the ops repo's design, not what this repo's pipeline does today. The
design runs the two modes (and `sign-apk.sh` for the APK) as separate jobs under separate macOS
users: the sign user alone holds the signing files, runs `/bin/bash package.sh sign` with the hash
the build job reported, and keeps the SDK, JDK and Xcode developer directory (which `xcrun`
resolves through `xcode-select`) unwritable by the build user.

The ops call form, for each sign step:

```sh
/usr/bin/env -i HOME="$HOME" PATH=/usr/bin:/bin:/usr/sbin:/sbin \
  /bin/bash -p /abs/checkout/scripts/release-env.sh run \
  SOTTO_ANDROID_KEYSTORE,...,ANDROID_HOME,JAVA_HOME -- \
  /bin/bash -p /abs/checkout/app/scripts/sign-apk.sh --sha256 <hex> unsigned.apk signed.apk
/usr/bin/env -i HOME="$HOME" PATH=/usr/bin:/bin:/usr/sbin:/sbin SOTTO_CODESIGN_IDENTITY=... \
  SOTTO_NOTARY_KEY=... SOTTO_NOTARY_KEY_ID=... SOTTO_NOTARY_ISSUER=... \
  /bin/bash -p /abs/checkout/mac-app/scripts/package.sh sign --input in.tar --sha256 <hex>
```

Script paths are absolute and inside the sign user's pinned checkout. The pin check
(`print-signing-hashes.sh`) and the sign step must read that same checkout, and the build user
must not be able to write to it. Every script runs under `/bin/bash -p` (privileged mode ignores `BASH_ENV`, `SHELLOPTS` and imported functions) with a clean PATH. `ANDROID_HOME` is required by `sign-apk.sh`; omit the three notary variables only for a build that is not notarized. The
sign phase drops `DEVELOPER_DIR`, `TMPDIR` and the proxy variables, so Xcode comes from
`xcode-select`, and timestamping and notarization need direct network access. The test tool
folder `SOTTO_TEST_TOOL_DIR` is refused next to a real identity or notary credentials. Until that lands, no-mode
`package.sh` and this repo's `release.yml` run both phases as one user with the signing keychain
unlocked, which is not a boundary (the build child can reach it through `/usr/bin/codesign`). Once
the ops workflow lands, disable the public release jobs.

`scripts/print-signing-hashes.sh <checkout>` prints the sha256 of every file the sign phase
executes, read from that checkout (`package.sh`, `stage-orchestrator.sh`, `sign-apk.sh`, the
entitlements and `release-env.sh`), and refuses a symlink at any listed path or parent. The ops
repo runs its own trusted copy of the script against the checkout it will sign from, pins the
output, and the owner reviews the diff whenever a signing script changes.

The build phase builds `--configuration release`, assembles `Sotto.app/Contents` around the
`SottoMenuBar` binary with an `Info.plist` rendered from the `Packaging` library, renders
the committed app icon `Resources/AppIcon.icns` into `Contents/Resources/AppIcon.icns`, stages the sidecar into
`Contents/MacOS` and the orchestrator folder (unsigned) into `Contents/Resources/sotto-orchestrator`.
The sign phase signs the orchestrator inside out first (`stage-orchestrator.sh`, in place), then
the sidecar, then the bundle (so a nested file does not invalidate the signature), and wraps it
in a `UDZO` `.dmg`. The version comes from the top-level [`../VERSION`](../VERSION).

### App icon

The icon is the committed `Resources/AppIcon.icns`, a build asset regenerated from the
commissioned logo in [`../brand/`](../brand/) with `brand/build-icons.sh`. `package.sh` copies
it to `Contents/Resources/AppIcon.icns`, and `CFBundleIconFile` names `AppIcon`. There is no
asset catalog: a SwiftPM build has no `actool` step, so an `.icns` is the portable form here.
The menu-bar item is not the icon: it stays the live `WaveformGlyph`, a health signal.

### Evaluation data

The bundle carries the evaluation data the orchestrator and the first-run Model step read.
`package.sh` stages `server/orchestrator/eval/comparison/<suite>/comparison.json` at
`Contents/Resources/EvalData/comparison/<suite>/comparison.json` and writes the suite name to
`EvalData/suite_version`. That marker is the one source for which suite the app reads (the
recommended model and the engine pin) and which one the frozen orchestrator reads
(`SOTTO_EVAL_DATA_DIR` is set from the bundle). The suite name comes from
`orchestrator.eval.baseline.SUITE_VERSION`, probed with `uv run --locked`, and the probe is
fatal. A missing `comparison.json` fails the build: without it every model reads "Not
evaluated" and none is recommended. The scorecards ship separately at
`Contents/Resources/EvalBaselines`.

### Bundled native service helpers

The supervisor resolves each service executable inside the bundle first
(`Contents/Resources/sotto-orchestrator`, then `Contents/MacOS`), then the standard
package-manager and system locations, never `PATH`. `package.sh` stages the helpers it can
build reproducibly:

- the Rust iroh sidecar (`sotto-sidecar`), built from [`../sidecar`](../sidecar).
- the orchestrator (`sotto-orchestrator`), a PyInstaller onedir folder built by
  `scripts/build-orchestrator.sh` and staged whole at `Contents/Resources/sotto-orchestrator/`
  (not `Contents/Helpers`, which codesign treats as nested code). Set `SOTTO_ORCHESTRATOR_BIN`
  to a prebuilt folder or single binary to skip the build (a dev override).

Ollama is not vendored (it is a large, separately-pinned third-party binary the runner
resolves from `/opt/homebrew/bin`, `/usr/local/bin`, or an install path an installer
provisions). The required fleet is the orchestrator, the sidecar, and Ollama. The Mac
speech services (Kokoro, whisper) are optional (on-device STT/TTS is canonical), are not
launched by default, and their absence is not an unhealthy state.

## Updates

Sotto updates itself, and only from releases the maintainer signed. There is no Sparkle
dependency: the mechanism is the `Updater` library, roughly 500 lines with the whole
path (feed, selection, verification, install) under unit test. Sparkle's *feed format*
and Ed25519 signing scheme are kept, so an existing Sparkle appcast works unchanged, but
the framework and its XPC services are not vendored into a SwiftPM-only bundle that has
no Xcode project to embed them with.

How it behaves:

- A build only checks for updates when it was packaged with both a feed URL and the
  matching public key (see below). A local `make package` bundle has neither, so it never
  checks, and the Settings pane says so.
- With a feed configured, Sotto reads it once a day (one HTTPS GET of a static file,
  carrying nothing about the user or the Mac) and shows what it found in Settings ->
  Updates. The user can turn that off; "Check now" is always there.
- Nothing downloads or installs without a click. A download is rejected unless its size
  matches the feed and its Ed25519 signature verifies against the key in the running
  bundle, so a compromised download host cannot hand the app a binary the maintainer did
  not sign.
- Installing mounts the image read-only, checks that the bundle inside carries Sotto's
  own identifier and an internally valid code signature (`codesign --verify` accepts an
  ad-hoc signature, so this catches a corrupt or half-copied bundle rather than an
  impostor; the Ed25519 signature is what makes the release trustworthy), copies it to a
  staging directory and re-checks it there after the quit, then hands
  a detached helper the swap: it waits for Sotto to quit, moves the live app aside (never
  deletes it first), copies the new one in, rolls back if the copy fails, and relaunches.

### Publishing a release

The signing key is the trust anchor. Generate it once on your own laptop, keep the private
half offline (never in this repository, never in CI, never pasted into a chat), and put only
the public half in `release.env` as `SOTTO_UPDATE_PUBLIC_KEY`:

Run this in a plain terminal with no agent attached, so the private half never reaches a
transcript or scrollback. It writes the pair straight to a file under `umask 077` and prints
only the public half:

```bash
mkdir -p ~/.config/sotto && chmod 700 ~/.config/sotto
( set -e; umask 077
  swift run --package-path mac-app sotto-package keygen > ~/.config/sotto/update-key.pair
  sed -n 's/^private: //p' ~/.config/sotto/update-key.pair > ~/.config/sotto/update-key
) || rm -f ~/.config/sotto/update-key ~/.config/sotto/update-key.pair
sed -n 's/^public: //p' ~/.config/sotto/update-key.pair
rm ~/.config/sotto/update-key.pair
```

The private half is now in `~/.config/sotto/update-key` (mode 600). The printed public value
goes in `release.env`. The release workflow packages the
bundle with the feed URL and that public key, so the shipped app can update. A local
`make package` bundle has neither and never checks.

After the workflow has filled the draft release, download its `.dmg` and run the helper on the
same laptop. It signs the disk image with the offline key and writes the feed that Pages serves
at `https://sotto.doyled-it.com/appcast.xml` (the file is `docs/appcast.xml`):

```bash
gh release download vX.Y.Z --pattern 'Sotto-*.dmg' --dir ~/Downloads
mac-app/scripts/make-appcast.sh \
  --dmg ~/Downloads/Sotto-X.Y.Z.dmg \
  --key ~/.config/sotto/update-key \
  --public-key "<the public value from release.env>" \
  --summary "One short line of what changed."
git add docs/appcast.xml
```

The helper refuses a key inside any git work tree, a key readable by group or others, a
download URL that is not HTTPS, and a signature that does not verify against `--public-key`
(or `SOTTO_UPDATE_PUBLIC_KEY`), so a wrong key file fails here and not on every installed app. The
enclosure points at the release asset (`https://github.com/doyled-it/sotto/releases/download/vX.Y.Z/Sotto-X.Y.Z.dmg`),
which exists for the public only after you publish the draft, so commit the feed at that step
(Owner runbook, step F), not before. Both the feed that is written and the feed that is read
go through the same `Appcast` type, so a published feed cannot drift into a shape the app
rejects. The feed holds one item, the latest release.

Not covered by CI: the swap itself replaces a running app bundle and relaunches it, which
needs a real signed install to exercise (`test:manual`). The unit gate asserts the exact
command sequence, the ordering (verify before copy, unmount after copy), and the helper
script's rollback, but not the reboot-in-place on hardware.

### Signing and notarization (credentialed)

Ad-hoc signing is enough to run the app on the machine that built it, but Gatekeeper
blocks an ad-hoc bundle downloaded from elsewhere. Distributing to other Macs needs a
Developer ID signature and Apple notarization. `package.sh` performs both when it has the
credentials: it signs with the hardened runtime, submits to Apple, staples the ticket to
the app and the `.dmg`, and re-verifies with `codesign` and `spctl`. The credentials are
the maintainer's Apple account material and never live in the repo (config-and-secrets.md
section 5).

#### One-time Apple-account setup

Do these once, then reuse the results for every release.

1. **Developer ID Application certificate.** With an Apple Developer Program membership,
   create a *Developer ID Application* certificate (developer.apple.com → Certificates, or
   Xcode → Settings → Accounts → Manage Certificates → + → Developer ID Application) and
   let it install into the login keychain of the Mac that runs the build. Confirm it is
   there and note its exact name:

   ```bash
   security find-identity -v -p codesigning
   # -> "Developer ID Application: Your Name (TEAMID)"
   ```

   The parenthesized `TEAMID` is your Team ID; record it (acceptance criterion for #94).

2. **App Store Connect API key for notarization.** In App Store Connect → Users and Access
   → Integrations → App Store Connect API, create a key with the **Developer** role and
   download the `AuthKey_<KEYID>.p8` **once** (Apple never re-serves it). Store it outside
   the repo, for example `~/Library/Application Support/SOTTO/AuthKey_<KEYID>.p8` with
   `chmod 600`. Note the **Key ID** (on the key row) and the **Issuer ID** (top of the API
   keys page).

#### Building a signed, notarized release

```bash
export SOTTO_CODESIGN_IDENTITY="Developer ID Application: Your Name (TEAMID)"
export SOTTO_NOTARY_KEY="$HOME/Library/Application Support/SOTTO/AuthKey_<KEYID>.p8"
export SOTTO_NOTARY_KEY_ID="<KEYID>"
export SOTTO_NOTARY_ISSUER="<ISSUER-UUID>"

./scripts/package.sh
```

The script signs (the bundled Python orchestrator gets `Signing/orchestrator.entitlements`;
everything else the plain hardened runtime), notarizes and staples the app, builds the
`.dmg`, then notarizes and staples that too. Notarization uploads to Apple and waits, so it
takes a minute or two. On success the final `spctl --assess` lines report `accepted`.

Set `SOTTO_CODESIGN_IDENTITY` alone (without the `SOTTO_NOTARY_*` trio) to sign without
notarizing, useful for a local check; that build still will not pass Gatekeeper on another
Mac. Set none of them for the default ad-hoc build.

#### Verifying on a clean Mac

The real test (acceptance criterion for #94) is a machine that never opted this developer
in. Copy the `.dmg` to another Mac (or a fresh user account), open it, drag the app to
Applications, and launch it. It should open with no Gatekeeper warning. To confirm the
staple offline, pull the network first: a stapled build launches without contacting Apple.

#### Automated releases (CI)

Once the manual build works, you never have to export those variables or run the script by
hand again. The release workflow runs the same `package.sh`, builds the signed, notarized
`.dmg` and the signed APK, and creates one draft GitHub Release holding both.

The workflow lives in the private ops repo `sotto-ops` (`.github/workflows/release.yml`), not in
this repository. This repository is public and has no self-hosted job: a runner serves private
repositories only, and that default is never overridden. The ops repo runs the build jobs on
the owner's signing runner, checks this repository out at one commit SHA, and publishes the
draft release back here with a fine-grained token (`SOTTO_RELEASES_TOKEN`, contents: write on
this repository only, 30 days at most). The ops repo's README is the owner runbook for the
repo, the runners, the runner user and both tokens.

This guide and `mac-app/CLAUDE.md` write your GitHub organization as an angle-bracketed
placeholder. Replace it once, when the organization is chosen. The command builds the token
from two halves, so it cannot rewrite its own text, and it is safe to run twice:

```bash
t="<""org"">"
for f in mac-app/README.md mac-app/CLAUDE.md; do sed -i '' "s/$t/your-org/g" "$f"; done
```

A release starts from `version-bump.yml`. When a `version:*` PR merges to `main`, that workflow
pushes the `vX.Y.Z` tag. It cannot start the release: this repository's token holds nothing on
`sotto-ops`, and that is intended. You start it, as the only writer of the ops repo, from
`main` with that tag: Actions -> Release -> Run workflow, or
`gh workflow run release.yml --repo <org>/sotto-ops --ref main -f tag=vX.Y.Z`. Your dispatch is
the approval. There is no second gate, because `sotto-ops` is a single-writer private repo.
The tag must match `vX.Y.Z` and be an ancestor of this repository's `main`; each job checks
both before it does anything else.

The jobs hold `contents: read` on the ops repo only, and their checkouts of this repository
keep no credentials, so no build step can read a write token. The `resolve` and `publish` jobs
run on GitHub-hosted runners, never on the signing machine, so no token of any kind ever sits
there. `publish` runs no repository code and holds the one write credential, in a single step.
It downloads the two artifacts and creates the release once, as a draft. You publish the draft
yourself after checking it. A failed build job therefore never leaves a half-published release.

The first job, `resolve`, fails closed unless the ops repo is still single-writer: exactly one
user with write access (the one who started the run), no outside collaborator, no pending
invitation and no fork. It also requires an active `v*` tag ruleset on this repository, with no
bypass actor, that forbids deleting, moving and updating those tags (owner step below). Then it
checks the tag, requires `VERSION` to equal the tag without the `v`, requires the tag's commit
to be an ancestor of `origin/main`, and resolves the tag to one commit SHA. `dmg` and `apk`
check out that SHA. `publish` refuses a release that is already published and never overwrites
its assets; it creates a draft only when no release exists, and fails if the tag now points at
a different commit than the one that was built. A token call that answers 401 stops the run
with a message that the token has expired.

The `if: github.ref == 'refs/heads/main'` guards, the tag checks and the preflight in the file
are consistency guards, not a security boundary. `gh workflow run release.yml --ref <branch>`
runs the copy of the file on that branch, and an edited copy can drop every check. The real
boundary is the owner setup in the ops repo's README: a single-writer private repo, a signing
runner registered to it alone (with a runner group limited to
`<org>/sotto-ops/.github/workflows/release.yml@refs/heads/main` where the organization has
groups), the runner service running as a dedicated macOS user, and the two repository secrets,
`RELEASE_AUDIT_TOKEN` and `SOTTO_RELEASES_TOKEN`, each a fine-grained token that expires in at
most 30 days. Plus one step in this repository, the required `v*` tag ruleset (owner runbook
step 4 below). The workflow creates none of it. `resolve` re-checks the repository and the
ruleset on every run and fails closed; the runner side it cannot see, so verify it yourself.

The signing key never enters GitHub. The `dmg` and `apk` jobs run only on the self-hosted
macOS runner that carries the signing material, selected by a `sotto-release` runner label, and read their
settings from the runner itself, in `~/.config/sotto/release.env`, never in repository
secrets. The signing identity comes from one place: the Developer ID `.p12` below. The job
builds a throwaway keychain from it and deletes it afterwards. The runner's login keychain is
never read or changed, so an identity that exists only there is not enough. Of the eight keys
below, only the identity name, the three notary values and the two update values go job-wide.
The `.p12` path and its password reach the keychain step alone.

The residual risk, stated plainly: a build step on this machine can read what its user can
read. `release-env.sh run` limits which environment variables a step sees, not the
filesystem, so a build input (a Gradle plugin, a crate, a wheel) that runs code during the
build could read `release.env` and the files it names. The runner service therefore runs as a
dedicated macOS user that owns the signing files in its own home (mode 600) and nothing else.
That keeps the owner's home and the offline update key out of reach. It does not hide the
signing files from the build. A later round splits build from signing into two users.

```bash
# On the release runner, once:
mkdir -p ~/.config/sotto
cat > ~/.config/sotto/release.env <<'EOF'
SOTTO_CODESIGN_IDENTITY=Developer ID Application: Your Name (TEAMID)
SOTTO_NOTARY_KEY=/Users/you/Library/Application Support/SOTTO/AuthKey_<KEYID>.p8
SOTTO_NOTARY_KEY_ID=<KEYID>
SOTTO_NOTARY_ISSUER=<ISSUER-UUID>
# The Developer ID cert + private key as a .p12, and its export password. The job
# signs from a throwaway keychain built from this, because the login keychain is not
# reliably usable by codesign in a headless CI session (errSecInternalComponent).
SOTTO_SIGN_P12=/Users/you/Library/Application Support/SOTTO/DeveloperID.p12
SOTTO_SIGN_P12_PASSWORD=<the .p12 export password>
# The update feed and the public half of the update key. Neither is secret: the public key
# ships inside every bundle. The job fails before building when either is missing.
SOTTO_UPDATE_FEED_URL=https://sotto.doyled-it.com/appcast.xml
SOTTO_UPDATE_PUBLIC_KEY=<the "public:" line from sotto-package keygen>
EOF
chmod 600 ~/.config/sotto/release.env
```

Export the `.p12` once from **Keychain Access**: find the *Developer ID Application*
certificate, expand it to include its private key, select both, right-click -> Export, save
as a `.p12`, and set an export password (that password is `SOTTO_SIGN_P12_PASSWORD`). Keep
the `.p12` off the repo, alongside the `.p8`.

Runner requirements:

- Xcode (for `codesign`, `notarytool`, `stapler`), Swift, and cargo must be installed on the
  runner. The macOS CI runner already has them.
- `uv` must be installed on the runner, with network access the first time: the job runs
  `uv python install 3.13` so the orchestrator build has the interpreter CI tests, and uv
  downloads it into its own data directory if it is missing.
- `uv` and `gh` must be on the PATH of the launchd runner service (it does not read your shell
  profile). The apk job adds only `JAVA_HOME/bin`.
- `openssl` (system default) for the ephemeral keychain password. No login-keychain unlock is
  needed anymore: the job creates, unlocks, uses, and deletes its own signing keychain, so the
  interactive `security set-key-partition-list` workaround is no longer required.

To move releases to a different Mac later, put the cert and `.p8` on it, create its
`release.env`, and register it to `sotto-ops` with the `sotto-release` label (then remove the
old runner).

### Android release APK

The same release run also builds the phone app and attaches `sotto-<version>.apk` to the
same GitHub Release as the `.dmg`. The `apk` job runs `./gradlew --no-daemon assembleRelease`,
then signs outside Gradle with `app/scripts/sign-apk.sh` (`zipalign`, then `apksigner sign`,
then `apksigner verify`). The key and its passphrase are not passed to Gradle and nothing goes
in repository secrets, but they sit on the runner, and a build step can read what the runner
user can read (see "Automated releases (CI)"). The job fails before the build, with the missing piece named, when
`release.env` lacks a key, the keystore or a pass file is missing, a pass file is not mode
600, or the runner has no Android SDK build-tools. It prints the signing certificate SHA-256
in the job summary.

Create the release key once, on the release runner. Keep it outside the repo:

```bash
keytool -genkeypair -v -keystore ~/.config/sotto/sotto-release.jks -alias sotto \
  -keyalg RSA -keysize 4096 -validity 10000
chmod 600 ~/.config/sotto/sotto-release.jks

# The passphrase you just chose, in a mode 600 file. Type it at the silent prompt, so it
# never reaches your shell history. The subshell keeps the umask to this one command.
( umask 077; IFS= read -rs pass; printf '%s\n' "$pass" > ~/.config/sotto/android-keystore.pass )
chmod 600 ~/.config/sotto/android-keystore.pass
```

Add these lines to `~/.config/sotto/release.env` (keep it mode 600):

```bash
SOTTO_ANDROID_KEYSTORE=/Users/you/.config/sotto/sotto-release.jks
SOTTO_ANDROID_KEY_ALIAS=sotto
SOTTO_ANDROID_KEYSTORE_PASS_FILE=/Users/you/.config/sotto/android-keystore.pass
# Only if the key has its own passphrase, different from the keystore's:
# SOTTO_ANDROID_KEY_PASS_FILE=/Users/you/.config/sotto/android-key.pass
# The toolchain. A launchd-run runner has none of these in its environment, so this file is
# where the SDK path is set (the job forwards these keys and no others from it):
ANDROID_HOME=/Users/you/Library/Android/sdk
ANDROID_SDK_ROOT=/Users/you/Library/Android/sdk
JAVA_HOME=/Library/Java/JavaVirtualMachines/temurin-17.jdk/Contents/Home
# The NDK the sidecar library is cross-compiled with (scripts/build-android-sidecar.sh):
ANDROID_NDK_HOME=/opt/homebrew/share/android-ndk
```

Write each line as `KEY=value` with no `export`. Quotes around a value, whitespace around the
key and value, CRLF line endings and a missing final newline are tolerated. Only the keys named in this section are read.

Then:

- Back up the keystore and its passphrase offline, in at least two places. Android refuses to
  update an installed app that is signed by a different key, so losing the keystore means
  every installed phone must uninstall and reinstall.
- Record the signing certificate SHA-256 once, from the first release's job summary or with
  `keytool -list -v -keystore ~/.config/sotto/sotto-release.jks -alias sotto`. Publish it with
  the release notes. Anyone can then check a downloaded APK:
  `apksigner verify --print-certs sotto-<version>.apk` must print the same digest.
- The runner needs a JDK 17 (`JAVA_HOME` above, checked before the build), the Android SDK with
  `build-tools` (zipalign and apksigner are found under `ANDROID_HOME` or `ANDROID_SDK_ROOT`,
  newest stable build-tools wins), the GitHub CLI (`gh`), the NDK, `cargo-ndk`, and the `aarch64-linux-android` rustup
  target.
- The wake-word models are not committed. The job downloads them from the `wake-models-v1`
  pre-release with `app/scripts/fetch-wake-models.sh` (checksums in `app/wakeword-models.sha256`)
  and fails before the build if one is missing or altered. It uses the GitHub CLI (`gh`) on the
  runner and the workflow's own token, so there is nothing else to
  set up. That token is read-only, and the script installs nothing before every hash verifies.
- The release is a draft until you publish it. The `publish` job runs only when both the
  `.dmg` and the APK jobs succeeded, so there is never a public release with one asset.
- `scripts/fetch-sherpa-models.sh` checks the sherpa AAR and every model archive against
  `scripts/sherpa-models.sha256` before use and fails on a mismatch or an HTTP error. The
  committed hashes are first-seen: compare them with the upstream release assets when you bump
  a version, and update them in the same change. `sentencepiece` is pinned.

### Owner runbook: the first release

Nothing here is automated, and nothing asks you to paste a secret into a chat or a file in
the repository. Do the steps in order. The release workflow never publishes: it fills a draft,
and only step F makes the app release public. Step B publishes the wake-word models as a
pre-release, which is not the app.

1. **A. Notarize the .dmg once, by hand.** The orchestrator now sits under
   `Contents/Resources/sotto-orchestrator/`, and Apple has not yet seen that layout. On the
   release laptop, with the identity and notary values from "Building a signed, notarized
   release" exported:

   ```bash
   cd mac-app
   ./scripts/package.sh
   xcrun stapler validate dist/Sotto-*.dmg
   spctl --assess --type execute --verbose=4 dist/Sotto.app
   ```

   Leave `SOTTO_UPDATE_FEED_URL` and `SOTTO_UPDATE_PUBLIC_KEY` unset for this run. Success is a
   notarization status of `Accepted` and `accepted` from both `spctl` lines. If Apple rejects
   it, stop. Read the reasons with
   `xcrun notarytool log <submission-id> --key "$SOTTO_NOTARY_KEY" --key-id "$SOTTO_NOTARY_KEY_ID" --issuer "$SOTTO_NOTARY_ISSUER"`
   and hand the log to the engineer. The fallback is a bundle-style layout (binaries in
   `Contents/Frameworks`, data in `Contents/Resources`), and it lands before anything else.
2. **B. Android signing and the wake models.** Follow "Android release APK" above: create the
   keystore and its mode 600 pass file, add the `SOTTO_ANDROID_*` and toolchain lines to
   `release.env`, and back the keystore up in two places. Then publish the five wake-word model
   files under the tag that `app/wakeword-models.sha256` names (`wake-models-v1`). Check the hashes first:

   ```bash
   cd /path/to/the/five/model/files
   shasum -a 256 -c <(grep -v '^#\|^release-tag' /path/to/sotto/app/wakeword-models.sha256)
   gh release create wake-models-v1 --repo doyled-it/sotto --prerelease \
     --title "Wake-word models v1" --notes "Models for the Hey Sotto wake word." \
     embedding_model.tflite hey_sotto.tflite hey_sotto_speaker.tflite melspectrogram.tflite voicematch_refs.bin
   ```
3. **C. The update key pair.** Run `keygen` as in "Publishing a release" above, in a plain terminal
   with no agent attached. Keep the private half in `~/.config/sotto/update-key` (mode 600) and
   back it up offline. Put the public half
   and `SOTTO_UPDATE_FEED_URL=https://sotto.doyled-it.com/appcast.xml` into `release.env`.
   Without both, the release job fails before it builds.
4. **Ops repo, runner and tag lock.** Complete the "Owner setup" section of the `sotto-ops`
   README: the private single-writer repo, the signing runner registered to it with the
   `sotto-release` label and running as a dedicated macOS user, and both repository secrets
   (`gh secret set RELEASE_AUDIT_TOKEN --repo <org>/sotto-ops`, and the same for
   `SOTTO_RELEASES_TOKEN`; fine-grained, 30 days at most). Then lock this repository's tags
   (required; `resolve` refuses to run without it):

   ```bash
   gh api -X POST repos/<org>/sotto/rulesets --input - <<'JSON'
   {"name": "release tags", "target": "tag", "enforcement": "active", "bypass_actors": [],
    "conditions": {"ref_name": {"include": ["refs/tags/v*"], "exclude": []}},
    "rules": [{"type": "deletion"}, {"type": "non_fast_forward"}, {"type": "update"}]}
   JSON
   ```

   Verify it: `gh api repos/<org>/sotto/rulesets --jq '.[] | select(.target == "tag") |
   {id, name, enforcement}'` lists it as `active`, and `gh api repos/<org>/sotto/rulesets/<id>
   --jq '{bypass_actors, rules: [.rules[].type]}'` shows no bypass actor and the three rule
   types. The rule leaves tag creation open, so `version-bump.yml` still pushes each new tag.
   Check that `uv` and `gh` are on the PATH of the launchd runner service (see "Runner
   requirements"). Confirm with `launchctl print gui/$(id -u)/<the runner's label> | grep -i
   path`, or run `command -v uv gh` from a workflow step on that runner.
5. **D. Run the release into a draft.** Merge a release PR (or this one) labeled `version:minor`.
   The bump pushes the tag. Then start the release from the ops repo, as its only writer:
   `gh workflow run release.yml --repo <org>/sotto-ops --ref main -f tag=vX.Y.Z`. Your dispatch
   is the approval and nothing waits on a second one. When it finishes, `gh release view
   vX.Y.Z` shows a draft on this repository with the `.dmg` and the `.apk`. The job summary
   prints the APK certificate SHA-256; write it down.
6. **E. Test on a clean Mac and the real phone.** Use a Mac, or a fresh user account, that has
   never run Sotto. Download the draft's `.dmg` in a browser (Safari), never with `gh`, which
   does not quarantine the file and so skips Gatekeeper. Precondition: this must print a
   value, and if it prints nothing the test proves nothing:

   ```bash
   xattr -p com.apple.quarantine ~/Downloads/Sotto-X.Y.Z.dmg
   ```

   Then check:
   - Gatekeeper opens the disk image and the app with no warning, with the network unplugged
     too (a stapled build needs no Apple lookup).
   - Run Sotto once straight from the mounted disk image, without copying it. Quit it, eject,
     reboot, and confirm the services still start (`grep -l Volumes ~/Library/LaunchAgents/com.doyled-it.sotto.*.plist`
     prints nothing).
   - Ollama.app with no command-line link: install the official Ollama app, decline its
     "install command line" prompt, and open Sotto. Dependencies must see the engine, not
     report it missing.
   - A Mac with no model yet: the Model step offers the recommended model with a Download
     button, and the Models pane offers it after launch.
   - Engine pin: compare the engine version Sotto reports with the live one
     (`curl -s localhost:11434/api/version`). A newer engine shows the amber note, not an error.
   - First orchestrator start: from a cold launch, Services shows the orchestrator ready
     inside the 120 s readiness window, with no restart loop (Gatekeeper scans every library
     the first time).
   - Install the `.apk` on the phone (allow the install prompt), then verify the fingerprint:
     `apksigner verify --print-certs sotto-X.Y.Z.apk` must print the digest from step D (verify on the
     computer first, then install).
   - Pair with the six-digit comparison and run one voice turn end to end.
7. **F. Publish.** Only after E passes.
   1. **Check the hosting first.** The repository is private, so a published release and its
      download URL return 404 to a stranger and to every installed app, and the appcast would
      look fine while no one can update. Before publishing, confirm both from a shell with no
      GitHub credentials (`env -u GH_TOKEN -u GITHUB_TOKEN` on a machine not logged in to `gh`,
      or another network) and a private browser window:

      ```bash
      curl -fsSIL "https://github.com/doyled-it/sotto/releases/download/vX.Y.Z/Sotto-X.Y.Z.dmg"
      ```

      That must end in a 200, and `https://github.com/doyled-it/sotto/releases` must load in a
      private window. If either fails, stop. The owner decides the hosting (repository
      visibility, or a public assets repository that holds the `.dmg` and `.apk`) before
      anything else in this step, and the `--url` given to `make-appcast.sh` and the
      quickstart links follow that decision.
   2. **Put the APK digest in the release notes.** Write the notes file and attach it. The
      digest is the one from step D:

      ```bash
      printf '%s\n\n%s\n\n%s\n' \
        '## Sotto X.Y.Z' \
        'APK signing certificate SHA-256: <the digest from step D>' \
        'Check it with `apksigner verify --print-certs sotto-X.Y.Z.apk`.' > ~/notes-X.Y.Z.md
      gh release edit vX.Y.Z --notes-file ~/notes-X.Y.Z.md
      ```

      Also fill the same digest into the "APK signing certificate digest" section of
      `docs/quickstart.md` in the appcast PR below, so one tampered release page cannot swap
      both the APK and its digest.
   3. **Generate the feed and publish.** Run `mac-app/scripts/make-appcast.sh` on the draft's
      `.dmg` (see "Publishing a release"; pass `--public-key` with the value from
      `release.env`), then `gh release edit vX.Y.Z --draft=false`. Commit `docs/appcast.xml`
      and `docs/quickstart.md` on a branch and merge it, so Pages serves them. The PR needs no
      `version:*` label and needs `[skip claude-md]` in its title or body. Last, open
      `https://sotto.doyled-it.com/appcast.xml` and confirm the item names the new version.

## Why a native supervisor, not just Docker

Docker on macOS cannot access the Apple GPU (a Hypervisor.framework limitation), so
a model inside a Mac container falls back to CPU and runs several times slower. The
resolution: run the model engine natively and supervise it from this app. The Docker
Compose path in [`../server/`](../server/) is for Linux hosts and the portable
reference build.

## Responsibilities (planned)

- Version-pin and provision native Ollama (resolved from its install path, not vendored).
- Start, stop, restart, and health-check the native services and the containers.
- Surface status in the menu bar and a simple settings window.
- Keep the tunnel client connected.

See [`../CLAUDE.md`](../CLAUDE.md) and https://sotto.doyled-it.com for the full design.
