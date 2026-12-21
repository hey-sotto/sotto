#!/bin/bash
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 SOTTO contributors

#
# Package the sotto macOS supervisor into a distributable .app bundle and .dmg, in two
# phases that share nothing but a tarball.
#
#   package.sh build
#       Everything that compiles or runs dependency code: swift build, cargo, the orchestrator
#       PyInstaller build and the eval suite-version probe. It assembles the UNSIGNED app
#       (sotto.app with the orchestrator folder staged unsigned) and writes
#       dist/unsigned/sotto-unsigned.tar plus dist/unsigned/build-manifest.txt (the tar's
#       sha256, then one `macho <sha256> <path>` line per Mach-O file). It never reads
#       SOTTO_CODESIGN_*, SOTTO_NOTARY_* or SOTTO_SIGN_* and never calls codesign, a keychain,
#       notarytool or hdiutil.
#
#   package.sh sign --input <tar> --sha256 <hex> [--manifest <file>]
#       Verifies the tar's sha256 first (non-zero exit on a mismatch, before anything is
#       unpacked), then unpacks it and runs only signing tools: codesign (inside out, hardened
#       runtime, entitlements), the stage-orchestrator.sh signing and post-sign verification,
#       hdiutil, notarytool, stapler, spctl and shasum. It runs no swift, cargo, uv, pip,
#       python from the repo, gradle or npm, so no dependency code ever runs next to the
#       signing material. With --manifest it also checks every Mach-O hash after unpacking.
#
#   package.sh
#       No mode: build, then sign the tar the build just made (the build runs with every
#       signing variable removed from its environment). This is what `make package` runs.
#
# The ops repo runs the two modes as separate jobs under separate macOS users, with the sign
# user running this file as `/bin/bash package.sh sign ...`, so a build step can never read the
# signing files. No-mode package.sh (make package) runs both phases as one user, which is NOT a
# boundary: the build child can reach an unlocked default keychain through /usr/bin/codesign. The signing scripts
# are pinned by mac-app/scripts/print-signing-hashes.sh <checkout>.
#
# The sign phase treats the tar as hostile. It copies the input into a private folder, hashes and
# extracts only that copy, lists the archive first and refuses absolute or `..` entries, symlinks,
# hard links, device and fifo entries and setuid or setgid modes, extracts without owners, xattrs,
# ACLs, file flags or Mac metadata, then checks the unpacked tree again. It resolves its signing
# tools by absolute system path, runs with PATH=/usr/bin:/bin:/usr/sbin:/sbin and drops every
# variable it does not need. The build phase refuses to start when a signing variable is set.
#
# The app and executable names come from the Packaging library (via sotto-package), so nothing
# here duplicates the bundle identity. The app icon is the committed brand asset
# Resources/AppIcon.icns (regenerated from brand/sotto-icon.svg by brand/build-icons.sh).
#
# Bundled service helpers. The supervisor resolves each service executable inside the bundle
# first (Contents/Resources/sotto-orchestrator for the orchestrator, then Contents/MacOS), then
# the standard package-manager and system locations, never PATH (see ProcessServiceRunner).
# The build phase stages the helpers it can build reproducibly: the Rust iroh sidecar
# (sotto-sidecar) and the orchestrator (a PyInstaller onedir folder at
# Contents/Resources/sotto-orchestrator/) and the Mac recognizer (the same shape at
# Contents/Resources/sotto-recognizer/, no model inside; scripts/check-recognizer-bundle.sh
# fails the build on a GPL library or a model). Ollama is not vendored. Kokoro is optional and
# is not staged here.
#
# Distribution signing and notarization (sign phase only). Set SOTTO_CODESIGN_IDENTITY to a
# Developer ID Application identity to sign with the hardened runtime. To also notarize, set
# the three SOTTO_NOTARY_* App Store Connect API credentials; the script then submits to Apple,
# staples the ticket to the app and the .dmg, and re-verifies with codesign and spctl. A plain
# build ad-hoc signs and skips notarization (see ../README.md). Credentials come from the
# environment, never the repo.
#
# The runner resolves Ollama in /opt/homebrew/bin and /usr/local/bin (never PATH). A missing
# speech service is not an unhealthy state (#242).
#
# Self-update: the built app checks for releases only when the build phase is given both a feed
# URL and the matching Ed25519 public key. Neither is committed, and a build made without them
# has no updater at all (the Settings pane says so), which is the case for a local build or a fork.
#
# Usage:
#   ./scripts/package.sh [build | sign --input TAR --sha256 HEX [--manifest FILE]]
#
# Environment:
#   SOTTO_DIST_DIR            Output directory (default: dist, relative to mac-app).
#   SOTTO_TEST_TOOL_DIR       Tests only: a folder searched first for signing tools. The sign
#                             phase refuses it next to a real identity or notary credentials.
#   build:
#   SOTTO_UPDATE_FEED_URL     HTTPS appcast URL stamped into Info.plist (optional).
#   SOTTO_UPDATE_PUBLIC_KEY   base64 Ed25519 public key releases are signed with
#                             (optional, required together with the feed URL).
#   SOTTO_RECOGNIZER_BIN      Dev override: a prebuilt recognizer folder (staged in place of a build).
#   SOTTO_ORCHESTRATOR_BIN    Dev override: a prebuilt orchestrator binary (staged in
#                             Contents/MacOS) or folder (staged in Contents/Resources) used
#                             instead of building one (default: unset, build).
#   CARGO_TARGET_DIR          Honored for the sidecar build output (cargo's own variable).
#   sign (all other variables are dropped; relative --input and --manifest paths resolve against
#   the caller's directory):
#   SOTTO_CODESIGN_IDENTITY   Developer ID to sign with (default: ad-hoc "-").
#   SOTTO_NOTARY_KEY          Path to the App Store Connect API .p8 key file. Set the
#   SOTTO_NOTARY_KEY_ID       three SOTTO_NOTARY_* together to notarize + staple after
#   SOTTO_NOTARY_ISSUER       signing; omit all three to sign without notarizing.
# Nothing below may run an external command, or find a tool through PATH, until the sign phase
# has fixed its environment. The launching job should still start this script with a clean
# environment (`env -i ... /bin/bash -p`); the purge is defense in depth, because an exported
# function named `builtin` could still run during it. `-p` ignores BASH_ENV, SHELLOPTS and
# imported functions altogether.
builtin unset -f unset set 2>/dev/null || true
for imported_function in $(builtin compgen -A function); do
    builtin unset -f "$imported_function"
done
builtin unset imported_function
builtin set -euo pipefail

invocation_dir="$PWD"
script_path="${BASH_SOURCE[0]}"

# Drop every variable the sign phase does not need and fix PATH to the system directories, so
# nothing the build user left in the environment or on PATH runs next to the signing material.
sanitize_sign_environment() {
    local var keep=" HOME USER LOGNAME SOTTO_CODESIGN_IDENTITY SOTTO_NOTARY_KEY SOTTO_NOTARY_KEY_ID SOTTO_NOTARY_ISSUER SOTTO_DIST_DIR SOTTO_TEST_TOOL_DIR "
    for var in $(builtin compgen -e); do
        case "$keep" in
        *" $var "*) ;;
        *) builtin unset "$var" 2>/dev/null || true ;;
        esac
    done
    local path_value="/usr/bin:/bin:/usr/sbin:/sbin"
    if [[ -n "${SOTTO_TEST_TOOL_DIR:-}" ]]; then
        path_value="$SOTTO_TEST_TOOL_DIR:$path_value"
    fi
    export PATH="$path_value"
}

# Sign mode fixes its environment before any other statement runs.
if [[ "${1:-}" == "sign" ]]; then
    sanitize_sign_environment
fi

script_dir="${script_path%/*}"
[[ "$script_dir" != "$script_path" ]] || script_dir="."
mac_app_dir="$(cd "$script_dir/.." && pwd)"
cd "$mac_app_dir"
# Absolute, so the no-mode build child still finds this file after the cd above.
script_path="$mac_app_dir/scripts/${script_path##*/}"

dist_dir="${SOTTO_DIST_DIR:-dist}"
unsigned_dir="$dist_dir/unsigned"
tar_name="sotto-unsigned.tar"
manifest_name="build-manifest.txt"

usage() {
    echo "usage: package.sh [build | sign --input TAR --sha256 HEX [--manifest FILE]]" >&2
    exit 2
}

# Print the sha256 of one file.
hash_of() {
    "${SHASUM:-shasum}" -a 256 "$1" | cut -d' ' -f1
}

# Mach-O test by `file`, matched with [[ ]] so pipefail cannot misread an early grep exit.
is_macho() {
    [[ "$("${FILE_TOOL:-file}" -b "$1")" == *Mach-O* ]]
}

# The variables only the sign phase may hold. The build phase refuses to run with any of them
# set, and the no-mode build child has them removed.
signing_variables() {
    builtin compgen -e | grep -E '^(SOTTO_(CODESIGN|NOTARY|SIGN|ANDROID_KEY)[A-Z0-9_]*|SOTTO_RELEASE_ENV|SIGN_KEYCHAIN)$' || true
}

# Make a path absolute against the directory the caller ran this script from.
absolute() {
    case "$1" in
    /*) printf '%s' "$1" ;;
    *) printf '%s/%s' "$invocation_dir" "$1" ;;
    esac
}

# Resolve a signing tool by absolute system path. A test seam folder (SOTTO_TEST_TOOL_DIR) is
# searched first; the ops workflow never sets it.
sys_tool() {
    local name="$1" dir
    if [[ -n "${SOTTO_TEST_TOOL_DIR:-}" && -x "$SOTTO_TEST_TOOL_DIR/$name" ]]; then
        printf '%s' "$SOTTO_TEST_TOOL_DIR/$name"
        return
    fi
    for dir in /usr/bin /bin /usr/sbin /sbin; do
        if [[ -x "$dir/$name" ]]; then
            printf '%s' "$dir/$name"
            return
        fi
    done
    echo "package.sh: required system tool not found: $name" >&2
    exit 1
}

# resolve_staged_links FOLDER: replace each symlink under FOLDER whose target resolves to a regular
# file inside FOLDER with a copy of that file. A link that dangles, names a directory or leaves
# FOLDER is left in place, so the staged-app check still refuses it.
resolve_staged_links() {
    local folder root link target
    folder="$1"
    root="$(cd "$folder" && pwd -P)"
    while IFS= read -r -d '' link; do
        target="$(realpath "$link" 2>/dev/null)" || continue
        [[ -f "$target" && "$target" == "$root"/* ]] || continue
        rm "$link"
        cp -p "$target" "$link"
    done < <(find "$folder" -type l -print0)
}

build_phase() {
    local version update_feed update_key
    version="$(tr -d '[:space:]' <../VERSION)"
    if [[ -z "$version" ]]; then
        echo "package.sh: could not read version from ../VERSION" >&2
        exit 1
    fi
    update_feed="${SOTTO_UPDATE_FEED_URL:-}"
    update_key="${SOTTO_UPDATE_PUBLIC_KEY:-}"
    if [[ -n "$update_feed" && -z "$update_key" ]] || [[ -z "$update_feed" && -n "$update_key" ]]; then
        echo "package.sh: set SOTTO_UPDATE_FEED_URL and SOTTO_UPDATE_PUBLIC_KEY together" >&2
        exit 1
    fi

    echo "==> Building release binaries (v$version)"
    swift build --configuration release

    local release_dir packager executable app_bundle release_bin
    release_dir="$(swift build --configuration release --show-bin-path)"
    packager="$release_dir/sotto-package"
    if [[ ! -x "$packager" ]]; then
        echo "package.sh: missing build artifact $packager" >&2
        exit 1
    fi

    # Names are single-sourced in the Packaging library so the copied binary, the bundle
    # directory, and CFBundleExecutable stay in lockstep.
    executable="$("$packager" executable-name)"
    app_bundle="$("$packager" app-name)" # e.g. sotto.app
    release_bin="$release_dir/$executable"
    if [[ ! -x "$release_bin" ]]; then
        echo "package.sh: missing build artifact $release_bin" >&2
        exit 1
    fi

    local stage_dir app_dir contents_dir
    stage_dir="$unsigned_dir/stage"
    app_dir="$stage_dir/$app_bundle"
    contents_dir="$app_dir/Contents"

    echo "==> Assembling the unsigned $app_bundle"
    rm -rf "$unsigned_dir"
    mkdir -p "$contents_dir/MacOS" "$contents_dir/Resources"
    cp "$release_bin" "$contents_dir/MacOS/$executable"
    local plist_args=(info-plist --version "$version")
    if [[ -n "$update_feed" ]]; then
        echo "==> Stamping the update feed: $update_feed"
        plist_args+=(--update-feed "$update_feed" --update-key "$update_key")
    else
        echo "==> No update feed configured; this build will not check for updates"
    fi
    "$packager" "${plist_args[@]}" >"$contents_dir/Info.plist"
    plutil -lint "$contents_dir/Info.plist" >/dev/null

    echo "==> Building the iroh sidecar (sotto-sidecar)"
    local sidecar_dir sidecar_bin
    sidecar_dir="$mac_app_dir/../sidecar"
    cargo build --release --manifest-path "$sidecar_dir/Cargo.toml"
    sidecar_bin="${CARGO_TARGET_DIR:-$sidecar_dir/target}/release/sotto-sidecar"
    if [[ ! -x "$sidecar_bin" ]]; then
        echo "package.sh: missing sidecar build artifact $sidecar_bin" >&2
        exit 1
    fi
    cp "$sidecar_bin" "$contents_dir/MacOS/sotto-sidecar"

    # The orchestrator: a self-contained PyInstaller onedir folder, staged whole (unsigned) at
    # Contents/Resources/sotto-orchestrator/. A failed build fails the package.
    # SOTTO_ORCHESTRATOR_BIN is a dev override naming a prebuilt single binary or folder.
    local orchestrator_bin="${SOTTO_ORCHESTRATOR_BIN:-}"
    if [[ -n "$orchestrator_bin" ]]; then
        echo "==> Using the SOTTO_ORCHESTRATOR_BIN override: $orchestrator_bin (not building)"
        if [[ -d "$orchestrator_bin" ]]; then
            cp -R "$orchestrator_bin" "$contents_dir/Resources/sotto-orchestrator"
        elif [[ -x "$orchestrator_bin" ]]; then
            cp "$orchestrator_bin" "$contents_dir/MacOS/sotto-orchestrator"
        else
            echo "package.sh: not an executable file or folder: $orchestrator_bin" >&2
            exit 1
        fi
    else
        echo "==> Building the orchestrator (PyInstaller onedir)"
        local build_dir="$unsigned_dir/orchestrator-build"
        "$mac_app_dir/scripts/build-orchestrator.sh" "$build_dir"
        cp -R "$build_dir/sotto-orchestrator" "$contents_dir/Resources/sotto-orchestrator"
        rm -rf "$build_dir"
    fi

    # The Mac recognizer: a self-contained PyInstaller onedir folder with no model, staged whole
    # (unsigned) at Contents/Resources/sotto-recognizer/. The bundle check fails the package on a
    # GPL library, an FFmpeg library, a model, or a missing libopus.
    local recognizer_bin="${SOTTO_RECOGNIZER_BIN:-}"
    if [[ -n "$recognizer_bin" ]]; then
        echo "==> Using the SOTTO_RECOGNIZER_BIN override: $recognizer_bin (not building)"
        cp -R "$recognizer_bin" "$contents_dir/Resources/sotto-recognizer"
    else
        echo "==> Building the recognizer (PyInstaller onedir)"
        local recognizer_build="$unsigned_dir/recognizer-build"
        "$mac_app_dir/scripts/build-recognizer.sh" "$recognizer_build"
        cp -R "$recognizer_build/sotto-recognizer" "$contents_dir/Resources/sotto-recognizer"
    fi
    # PyInstaller leaves file symlinks in _internal (the sherpa-onnx and onnxruntime dylibs point into
    # sherpa_onnx/lib). The sign phase refuses links, so replace each one that resolves to a regular
    # file inside this folder with a copy of it. Anything else (a dangling link, a directory, a target
    # outside the folder) is left for the check below to refuse.
    resolve_staged_links "$contents_dir/Resources/sotto-recognizer"
    /bin/bash "$mac_app_dir/scripts/check-recognizer-bundle.sh" "$contents_dir/Resources/sotto-recognizer"

    # The app icon (Dock + Finder). CFBundleIconFile in the rendered plist names AppIcon, so
    # the .icns must land at Contents/Resources/AppIcon.icns.
    local icon_src="Resources/AppIcon.icns"
    if [[ -f "$icon_src" ]]; then
        cp "$icon_src" "$contents_dir/Resources/AppIcon.icns"
    else
        echo "package.sh: WARNING: $icon_src missing; bundle will use the generic icon" >&2
    fi

    # Packaged sotto Evaluation baselines (#379). These are committed reference reports
    # generated on the reference host (docs/benchmarks/model-tiers.md, "sotto Evaluation
    # baselines"), one per measured model. They ship at Contents/Resources/EvalBaselines
    # so PackagedBaselines.swift can read them with no network and no live model. The suite
    # version is derived from orchestrator.eval.baseline.SUITE_VERSION via uv, which
    # build-orchestrator.sh already requires. The probe is fatal: the bundle's EvalData marker and
    # comparison.json must name the suite the frozen orchestrator reads, so a guessed fallback could
    # ship an app whose first run recommends one model while the server recommends none.
    local orchestrator_dir="$mac_app_dir/../server/orchestrator"
    local eval_suite_version
    if ! eval_suite_version="$(cd "$orchestrator_dir" && uv run --locked python -c 'from orchestrator.eval.baseline import SUITE_VERSION; print(SUITE_VERSION)')" \
        || [[ -z "$eval_suite_version" ]]; then
        echo "package.sh: could not derive the eval suite version from orchestrator.eval.baseline (is uv installed and uv.lock current?)" >&2
        exit 1
    fi
    local eval_baselines_src="$mac_app_dir/../server/orchestrator/eval/baselines/$eval_suite_version"
    local eval_baselines_dest="$contents_dir/Resources/EvalBaselines"
    mkdir -p "$eval_baselines_dest"
    local staged_baselines=0 baseline_file
    if [[ -d "$eval_baselines_src" ]]; then
        for baseline_file in "$eval_baselines_src"/*.json; do
            [[ -e "$baseline_file" ]] || continue
            cp "$baseline_file" "$eval_baselines_dest/"
            staged_baselines=$((staged_baselines + 1))
        done
    fi
    echo "==> $staged_baselines eval baselines staged"

    # The orchestrator's evaluation data (#418): the packaged cross-model comparison it reads
    # to name the recommended model and give each installed model its verdict. A packaged
    # orchestrator is not a source checkout, so it cannot find eval/ beside its own code; the
    # supervisor points SOTTO_EVAL_DATA_DIR at Contents/Resources/EvalData
    # (ServiceSpec.evalDataDirectoryName), laid out as comparison/<suite>/comparison.json, the
    # layout the orchestrator reads. Only comparison.json is read at runtime: models.json is an
    # input to building it, and the baselines above are read by the app, not the orchestrator.
    # A bundle without it would show every model as not evaluated, so its absence fails the build.
    local eval_data_dest="$contents_dir/Resources/EvalData"
    local eval_comparison_src="$orchestrator_dir/eval/comparison/$eval_suite_version/comparison.json"
    if [[ ! -f "$eval_comparison_src" ]]; then
        echo "package.sh: missing $eval_comparison_src; the bundle would have no recommended model" >&2
        exit 1
    fi
    mkdir -p "$eval_data_dest/comparison/$eval_suite_version"
    cp "$eval_comparison_src" "$eval_data_dest/comparison/$eval_suite_version/comparison.json"
    # Names the one suite the orchestrator reads (its SUITE_VERSION), so the app reads the same
    # comparison.json for the first-run recommendation.
    printf '%s\n' "$eval_suite_version" > "$eval_data_dest/suite_version"
    echo "==> Eval comparison staged at $eval_data_dest"

    # The sign phase refuses links and special files, so fail here, where the cause is visible.
    local odd
    odd="$(find "$stage_dir" ! -type f ! -type d | head -n 1)"
    if [[ -n "$odd" ]]; then
        echo "package.sh: the staged app holds a symlink or non-regular file, which the sign phase refuses: $odd" >&2
        exit 1
    fi

    echo "==> Writing $unsigned_dir/$tar_name"
    COPYFILE_DISABLE=1 tar -cf "$unsigned_dir/$tar_name" -C "$stage_dir" "$app_bundle"
    {
        printf '%s  %s\n' "$(hash_of "$unsigned_dir/$tar_name")" "$tar_name"
        local file
        while IFS= read -r file; do
            if is_macho "$stage_dir/$file"; then
                printf 'macho %s %s\n' "$(hash_of "$stage_dir/$file")" "$file"
            fi
        done < <(cd "$stage_dir" && find "$app_bundle" -type f | LC_ALL=C sort)
    } > "$unsigned_dir/$manifest_name"
    rm -rf "$stage_dir"
    echo "==> Built $unsigned_dir/$tar_name (manifest: $unsigned_dir/build-manifest.txt)"
}

# The test tool folder replaces every system tool, so it must never run beside real signing
# material. It is allowed only with the ad-hoc identity (no notary credentials) or an identity named
# "Sotto Test Identity" (notary key, if any, inside the tool folder).
refuse_test_seam_in_a_real_run() {
    [[ -n "${SOTTO_TEST_TOOL_DIR:-}" ]] || return 0
    case "${SOTTO_CODESIGN_IDENTITY:--}" in
    "Sotto Test Identity"*)
        # Real notary credentials must not reach a fake xcrun: the key has to sit in the tool folder.
        [[ -z "${SOTTO_NOTARY_KEY:-}${SOTTO_NOTARY_KEY_ID:-}${SOTTO_NOTARY_ISSUER:-}" ]] && return 0
        case "${SOTTO_NOTARY_KEY:-}" in
        "$SOTTO_TEST_TOOL_DIR"/*) return 0 ;;
        esac
        ;;
    -) [[ -z "${SOTTO_NOTARY_KEY:-}${SOTTO_NOTARY_KEY_ID:-}${SOTTO_NOTARY_ISSUER:-}" ]] && return 0 ;;
    esac
    echo "package.sh: SOTTO_TEST_TOOL_DIR is set but a real identity or notary credentials are too; refusing to sign with test tools" >&2
    exit 1
}

# Refuse a path in the manifest or archive that is absolute or climbs out of the folder.
unsafe_path() {
    case "$1" in
    /* | .. | ../* | */.. | */../*) return 0 ;;
    esac
    return 1
}

sign_phase() {
    local input="" expected="" manifest=""
    while [[ $# -gt 0 ]]; do
        case "$1" in
        --input) input="${2:-}"; shift 2 ;;
        --sha256) expected="${2:-}"; shift 2 ;;
        --manifest) manifest="${2:-}"; shift 2 ;;
        *) usage ;;
        esac
    done
    [[ -n "$input" && -n "$expected" ]] || usage
    if [[ ! "$expected" =~ ^[0-9a-f]{64}$ ]]; then
        echo "package.sh: --sha256 must be 64 lowercase hex characters" >&2
        exit 2
    fi
    input="$(absolute "$input")"
    [[ -z "$manifest" ]] || manifest="$(absolute "$manifest")"
    if [[ ! -f "$input" ]]; then
        echo "package.sh: input tar not found: $input" >&2
        exit 1
    fi

    sanitize_sign_environment
    refuse_test_seam_in_a_real_run
    SHASUM="$(sys_tool shasum)"
    FILE_TOOL="$(sys_tool file)"
    local tar_tool plutil_tool codesign_tool ditto_tool xcrun_tool hdiutil_tool spctl_tool
    tar_tool="$(sys_tool tar)"
    plutil_tool="$(sys_tool plutil)"
    codesign_tool="$(sys_tool codesign)"
    ditto_tool="$(sys_tool ditto)"
    xcrun_tool="$(sys_tool xcrun)"
    hdiutil_tool="$(sys_tool hdiutil)"
    spctl_tool="$(sys_tool spctl)"

    # The input is copied into a private folder first (mode 700, owned by this user). Only the
    # copy is hashed, listed and extracted, so a writer who swaps the original after the hash
    # check cannot get other bytes signed.
    priv="$(mktemp -d)"
    work=""
    trap 'rm -rf "$priv" ${work:+"$work"}' EXIT
    cp "$input" "$priv/input.tar"
    [[ -z "$manifest" ]] || { [[ -f "$manifest" ]] || { echo "package.sh: manifest not found: $manifest" >&2; exit 1; }; cp "$manifest" "$priv/manifest.txt"; }
    local copy="$priv/input.tar"

    # The hash comes first: nothing is unpacked, and no signing variable is read, until the
    # bytes are the ones the build phase reported.
    local actual
    actual="$(hash_of "$copy")"
    if [[ "$actual" != "$expected" ]]; then
        echo "package.sh: sha256 mismatch for $input (expected $expected, got $actual)" >&2
        exit 1
    fi

    local identity notary_key notary_key_id notary_issuer have_notary_creds=false
    identity="${SOTTO_CODESIGN_IDENTITY:--}"
    notary_key="${SOTTO_NOTARY_KEY:-}"
    notary_key_id="${SOTTO_NOTARY_KEY_ID:-}"
    notary_issuer="${SOTTO_NOTARY_ISSUER:-}"
    if [[ -n "$notary_key" && -n "$notary_key_id" && -n "$notary_issuer" ]]; then
        have_notary_creds=true
    elif [[ -n "$notary_key$notary_key_id$notary_issuer" ]]; then
        echo "package.sh: set SOTTO_NOTARY_KEY, SOTTO_NOTARY_KEY_ID, and SOTTO_NOTARY_ISSUER together" >&2
        exit 1
    fi

    # List the archive before extracting any of it. Names must be relative and stay inside the
    # folder. The verbose listing starts each line with a type and mode: only regular files and
    # directories pass (a symlink, hard link, device or fifo shows another first character), and
    # a setuid or setgid bit is refused.
    local entry mode_field
    while IFS= read -r entry; do
        if unsafe_path "$entry"; then
            echo "package.sh: refusing archive entry $entry" >&2
            exit 1
        fi
    done < <("$tar_tool" -tf "$copy")
    while IFS= read -r entry; do
        mode_field="${entry%% *}"
        if [[ "${mode_field:0:1}" != "-" && "${mode_field:0:1}" != "d" ]]; then
            echo "package.sh: refusing archive entry that is not a regular file or directory: $entry" >&2
            exit 1
        fi
        if [[ "${mode_field:3:1}" == [sS] || "${mode_field:6:1}" == [sS] ]]; then
            echo "package.sh: refusing archive entry with a setuid or setgid mode: $entry" >&2
            exit 1
        fi
    done < <("$tar_tool" -tvf "$copy")

    mkdir -p "$dist_dir"
    work="$(mktemp -d "$dist_dir/.sign-work.XXXXXX")"
    echo "==> Unpacking the verified archive"
    "$tar_tool" -xf "$copy" -C "$work" --no-same-owner \
        --no-xattrs --no-acls --no-fflags --no-mac-metadata

    # The tree is checked again after extraction. Nothing below follows a link, because none
    # is allowed: every path signed later is a regular file inside the work folder.
    local odd
    odd="$(LC_ALL=C find "$work" -name '*[[:cntrl:]]*' | head -n 1)"
    if [[ -n "$odd" ]]; then
        echo "package.sh: refusing archive entry with a control character in its name" >&2
        exit 1
    fi
    odd="$(find "$work" ! -type f ! -type d | head -n 1)"
    if [[ -n "$odd" ]]; then
        echo "package.sh: refusing archive entry that unpacked as a link or special file: $odd" >&2
        exit 1
    fi
    odd="$(find "$work" -type f -links +1 | head -n 1)"
    if [[ -n "$odd" ]]; then
        echo "package.sh: refusing archive entry with a hard link: $odd" >&2
        exit 1
    fi
    odd="$(find "$work" -type f \( -perm -4000 -o -perm -2000 \) | head -n 1)"
    if [[ -n "$odd" ]]; then
        echo "package.sh: refusing archive entry with a setuid or setgid mode: $odd" >&2
        exit 1
    fi

    # The manifest is a cross-check against the build job's record. It adds no trust beyond the
    # verified hash (the same job wrote both), but it must agree exactly: line 1 is the verified
    # tar hash, every path is relative, and the Mach-O files listed are exactly the Mach-O files
    # found in the unpacked tree, each with the listed hash.
    if [[ -n "$manifest" ]]; then
        local manifest_copy="$priv/manifest.txt" first kind sum path bad=0 line_number=0
        first="$(head -n 1 "$manifest_copy" | cut -d' ' -f1)"
        if [[ "$first" != "$expected" ]]; then
            echo "package.sh: the manifest does not start with the verified tar hash" >&2
            exit 1
        fi
        : > "$priv/listed"
        while read -r kind sum path; do
            line_number=$((line_number + 1))
            [[ "$kind" == "macho" ]] || continue
            if unsafe_path "$path"; then
                echo "package.sh: refusing manifest path $path" >&2
                exit 1
            fi
            printf '%s\n' "$path" >> "$priv/listed"
            if [[ ! -f "$work/$path" || "$(hash_of "$work/$path")" != "$sum" ]]; then
                echo "package.sh: manifest hash mismatch: $path" >&2
                bad=1
            fi
        done < "$manifest_copy"
        local found
        while IFS= read -r found; do
            if is_macho "$work/$found" && ! grep -qxF -- "$found" "$priv/listed"; then
                echo "package.sh: Mach-O file not listed in the manifest: $found" >&2
                bad=1
            fi
        done < <(cd "$work" && find . -type f | sed 's|^\./||' | LC_ALL=C sort)
        [[ "$bad" -eq 0 ]] || exit 1
    fi

    local unpacked app_bundle app_base app_dir contents_dir version dmg_path
    unpacked=("$work"/*.app)
    if [[ ${#unpacked[@]} -ne 1 || ! -d "${unpacked[0]}" ]]; then
        echo "package.sh: the archive must hold exactly one .app" >&2
        exit 1
    fi
    app_bundle="$(basename "${unpacked[0]}")"
    app_base="${app_bundle%.app}"
    app_dir="$dist_dir/$app_bundle"
    contents_dir="$app_dir/Contents"
    version="$("$plutil_tool" -extract CFBundleShortVersionString raw -o - "${unpacked[0]}/Contents/Info.plist")"
    if [[ ! "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
        echo "package.sh: refusing the app's version, which is not digits like 1.2.3: $version" >&2
        exit 1
    fi
    rm -rf "$app_dir"
    mv "${unpacked[0]}" "$app_dir"
    dmg_path="$dist_dir/$app_base-$version.dmg"

    # Sign bottom-up: the nested helpers first, then the outer bundle. codesign does not
    # recurse into non-main executables in Contents/MacOS, so an unsigned staged helper
    # would leave the bundle failing --deep verification and Apple notarization.
    local codesign_args=(--force)
    if [[ "$identity" == "-" ]]; then
        echo "==> Ad-hoc signing (set SOTTO_CODESIGN_IDENTITY to sign for distribution)"
        codesign_args+=(--sign -)
    else
        echo "==> Signing with Developer ID: $identity"
        codesign_args+=(--options runtime --timestamp --sign "$identity")
    fi

    # The orchestrator is signed in place, inside out, by stage-orchestrator.sh (it alone gets
    # Signing/orchestrator.entitlements) and its signatures are verified there.
    local recognizer_source="$contents_dir/Resources/sotto-recognizer"
    if [[ -d "$recognizer_source" ]]; then
        SOTTO_STAGE_NAME=sotto-recognizer SOTTO_CODESIGN_IDENTITY="$identity" \
            SOTTO_TEST_CODESIGN="${SOTTO_TEST_TOOL_DIR:+$SOTTO_TEST_TOOL_DIR/codesign}" \
            /bin/bash "$mac_app_dir/scripts/stage-orchestrator.sh" \
            "$recognizer_source" "$contents_dir" "$mac_app_dir/Signing/orchestrator.entitlements"
    fi
    local orchestrator_source="$contents_dir/Resources/sotto-orchestrator"
    if [[ ! -d "$orchestrator_source" ]]; then
        orchestrator_source="$contents_dir/MacOS/sotto-orchestrator"
    fi
    SOTTO_CODESIGN_IDENTITY="$identity" SOTTO_TEST_CODESIGN="${SOTTO_TEST_TOOL_DIR:+$SOTTO_TEST_TOOL_DIR/codesign}" \
        /bin/bash "$mac_app_dir/scripts/stage-orchestrator.sh" \
        "$orchestrator_source" "$contents_dir" "$mac_app_dir/Signing/orchestrator.entitlements"

    "$codesign_tool" "${codesign_args[@]}" "$contents_dir/MacOS/sotto-sidecar"
    "$codesign_tool" "${codesign_args[@]}" "$app_dir"

    # Notarization. Apple must scan and approve a Developer-ID build or Gatekeeper blocks it on
    # a Mac that never opted the developer in. It runs only when signed for distribution AND the
    # App Store Connect API credentials are present, so an ad-hoc build and a signed but
    # uncredentialed build both complete and skip this step.
    local notary_args=()
    if [[ "$identity" != "-" && "$have_notary_creds" == true ]]; then
        if [[ ! -f "$notary_key" ]]; then
            echo "package.sh: SOTTO_NOTARY_KEY does not point at a file: $notary_key" >&2
            exit 1
        fi
        notary_args=(--key "$notary_key" --key-id "$notary_key_id" --issuer "$notary_issuer")

        # Staple the app first, so the copy inside the .dmg carries its own notarization
        # ticket and launches on a clean, offline Mac. notarytool takes a zip of the app.
        echo "==> Notarizing the app bundle (this uploads to Apple and waits)"
        local app_zip="$dist_dir/$app_base-app.zip"
        rm -f "$app_zip"
        "$ditto_tool" -c -k --keepParent "$app_dir" "$app_zip"
        "$xcrun_tool" notarytool submit "$app_zip" "${notary_args[@]}" --wait
        rm -f "$app_zip"
        "$xcrun_tool" stapler staple "$app_dir"
    fi

    echo "==> Building $dmg_path"
    rm -f "$dmg_path"
    "$hdiutil_tool" create -quiet -volname "$app_base" -srcfolder "$app_dir" -ov -format UDZO "$dmg_path"

    if [[ "$identity" != "-" && "$have_notary_creds" == true ]]; then
        # Sign, then notarize and staple the .dmg too, so the downloaded disk image
        # itself passes Gatekeeper before it is ever opened.
        echo "==> Notarizing the .dmg"
        "$codesign_tool" --force --timestamp --sign "$identity" "$dmg_path"
        "$xcrun_tool" notarytool submit "$dmg_path" "${notary_args[@]}" --wait
        "$xcrun_tool" stapler staple "$dmg_path"

        echo "==> Verifying the signed, notarized build"
        "$codesign_tool" --verify --deep --strict --verbose=2 "$app_dir"
        # Gatekeeper's own assessment of the launchable app and the disk image.
        "$spctl_tool" --assess --type execute --verbose=4 "$app_dir"
        "$spctl_tool" --assess --type open --context context:primary-signature --verbose=4 "$dmg_path"
    elif [[ "$identity" != "-" ]]; then
        echo "==> Signed for distribution but NOT notarized"
        echo "    Set SOTTO_NOTARY_KEY / SOTTO_NOTARY_KEY_ID / SOTTO_NOTARY_ISSUER to notarize."
        echo "    An un-notarized Developer ID build is blocked by Gatekeeper off this Mac."
    fi

    echo "==> Done"
    echo "    app: $mac_app_dir/$app_dir"
    echo "    dmg: $mac_app_dir/$dmg_path"
}

# No mode: build in a child process with every signing variable removed, then sign its tar.
build_then_sign() {
    local var
    (
        for var in $(signing_variables); do
            unset "$var"
        done
        exec /bin/bash "$script_path" build
    )
    sign_phase --input "$unsigned_dir/$tar_name" --sha256 "$(hash_of "$unsigned_dir/$tar_name")" \
        --manifest "$unsigned_dir/$manifest_name"
}

# A build with signing material in its environment would hand it to every dependency hook.
refuse_signing_environment() {
    local found
    found="$(signing_variables | tr '\n' ' ')"
    if [[ -n "${found// /}" ]]; then
        echo "package.sh: build refuses to run with signing variables set: ${found}. Unset them (the build phase never needs them)." >&2
        exit 1
    fi
}

case "${1:-}" in
build)
    [[ $# -eq 1 ]] || usage
    refuse_signing_environment
    build_phase
    ;;
sign)
    shift
    sign_phase "$@"
    ;;
"")
    build_then_sign
    ;;
*)
    usage
    ;;
esac
