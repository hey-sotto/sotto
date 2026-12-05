# Security Policy

sotto is a privacy-first project. Its entire reason to exist is to keep your audio,
your text, and your intent on hardware you control. Security and privacy reports are
taken seriously and handled privately.

## Supported Versions

sotto is in early, active development. Security fixes are applied to the latest
released version on the `main` branch. Older versions do not receive patches.
Please upgrade to the latest release.

| Version | Supported |
| --- | --- |
| Latest release (`main`) | Yes |
| Older releases | No |

## Reporting a Vulnerability

**Please do not report security vulnerabilities through public GitHub issues.**

Report privately through GitHub's
[Security Advisories](https://github.com/hey-sotto/sotto/security/advisories/new)
flow. This creates a report visible only to the maintainers.

If you cannot use GitHub, email `security@sotto.doyled-it.com` instead. The advisory flow is
preferred because it keeps the report, the discussion and the fix in one private place.

When reporting, please include as much of the following as you can:

- A description of the issue and its potential impact
- Which component is affected (orchestrator, Android app, macOS app, transport)
- Steps to reproduce, ideally a minimal proof of concept
- Versions and environment (OS, app build, server commit)
- Any logs, stack traces, or screenshots that help demonstrate the issue

## Privacy and data handling

sotto's design minimizes what exists to attack in the first place:

- Audio is ephemeral. It is transcribed, acted on, and discarded. Only the rolling text context is kept.
- The canonical chat, project, and memory store lives on hardware the user controls (SQLite on the Mac, or Postgres in the container stack). There is no project-operated cloud.
- The only network hop between devices is a direct, end-to-end-encrypted peer-to-peer link (iroh over QUIC), where the app dials the Mac by its public key. There is no hosted control plane brokering keys; the user holds them.
- The trust model assumes the two paired devices are trusted and everything else is not trusted with plaintext. A relay, used only as fallback when peers cannot establish a direct path, forwards ciphertext and never sees content.

A vulnerability that causes audio, transcripts, or conversation data to leak off the
user's devices, or that weakens the encrypted transport, is considered high severity.

## Scope

In scope:

- **Orchestrator (`server/`)**: API authentication and authorization, endpoint input handling, TLS and tunnel binding, the chat/project/memory store, and the deploy scripts and compose files.
- **Android app (`app/`)**: local storage and keystore use, exported components and IPC/intents, the notification listener and Shizuku bridge, the tool permission model, and network calls over the tunnel.
- **macOS app (`mac-app/`)**: keychain usage, local data files, entitlements and sandboxing, the bundled service supervision, and any update mechanism.
- **Transport**: the iroh link, public-key peer authentication and pairing, and any relay used for fallback (which must only ever forward ciphertext).

Out of scope:

- Vulnerabilities in upstream software sotto orchestrates or depends on (GrapheneOS, Android, macOS, Ollama, iroh, Kokoro, whisper.cpp, Parakeet, FastAPI). Please report those to the upstream project.
- Issues that require an attacker to already have local shell or device access with the same privileges as the user.
- Denial of service caused by deliberately abusive load against a self-hosted instance.

## Response Expectations

This is a small project, so response times are best-effort rather than contractual:

- **Acknowledgement:** within 7 days of the report
- **Initial assessment:** within 14 days
- **Fix or mitigation:** depends on severity and complexity; critical issues are prioritized

You will be credited in the release notes for the fix unless you request otherwise.

## Safe Harbor

Good-faith security research conducted in line with this policy is welcome. We will
not pursue legal action for research that:

- Avoids harm to users or their data
- Does not access data beyond what is needed to demonstrate the issue
- Gives the project reasonable time to respond before public disclosure
