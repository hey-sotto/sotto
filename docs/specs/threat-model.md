# sotto Threat Model and Default-Deny Posture

> Status: living contract. This document is the authoritative statement of what
> sotto defends, from whom, and how the default-deny posture is enforced. It
> consolidates the security intent in `docs/index.html` section 16 (Security and
> privacy posture) into an implementable model. It will change as the system
> evolves. When code and this document disagree, fix one of them in the same pull
> request. When this document and a lower-level contract (transport, tools,
> config) disagree, the lower-level contract wins for wire and storage detail and
> this document is corrected. No em dashes appear in this file by policy.

## 0. Scope and audience

This document is for anyone deploying, extending, or reviewing sotto who needs to
reason about its security properties. It answers four questions:

1. What are we protecting (section 1, assets)?
2. Where are the trust boundaries (section 2)?
3. Who is the adversary, and what can they do (section 3)?
4. How does the default-deny posture close each exposure (section 4)?

It is deliberately a threat model, not a control implementation guide. Each
control names the contract that enforces it (section 8) so a reader can trace a
claim to enforceable code.

The one architectural fact that shapes everything: sotto is two trusted devices
and one encrypted link. A GrapheneOS phone is the microphone and the hands, a Mac
mini at home is the brain, and an iroh peer-to-peer link is the only network hop
between them. No third-party AI provider ever sees the audio, the text, or the
intent, because the audio is transcribed, the tokens are generated, and the
speech is synthesized entirely on hardware the operator owns. Removing that
exposure is the design's central privacy claim, so the threat model treats "data
leaves to a third party" as a class of failure to be prevented, not mitigated.

## 1. Assets

What an attacker would want, ranked by sensitivity.

| Asset | Where it lives | Why it matters |
| --- | --- | --- |
| The iroh identity secret keys | The platform key store (macOS Keychain, Android Keystore), with a 0600 `<state-dir>/node.key` file as the current fallback | Whoever holds a device's secret key can impersonate that peer. This is the root of the whole trust model. |
| The rolling text context | The Mac canonical store (`server/orchestrator`), SQLite by default | Chats, projects, and (later) memory are the user's private thoughts and instructions. |
| Live audio in flight | Ephemeral, in memory during a turn only: on the phone, and on the Mac during the decode when Mac transcription is on | A voice turn carries speech before it is transcribed. When Mac transcription is on, the audio crosses the phone to Mac boundary and sits in the recognizer service's memory for the decode only. It is never persisted (section 4). |
| Device capabilities | The phone (SMS, calls, calendar, location, Shizuku actions) | A tool call is a real-world action. Misuse sends messages, places calls, or changes device state. |
| The tool enablement policy | The Mac canonical store (`tool_policy` table) | The policy is what stands between the model and every high-risk capability. |
| The NodeId allowlist | The Mac sidecar trust file | The list of peers allowed to connect at all. |

## 2. Trust boundaries

A trust boundary is a point where data or control crosses between parties with
different privilege. sotto has few of them by design, and that is the point.

- **The two endpoints are trusted; everything between them is not.** The phone
  and the Mac authenticate each other by public key and are the only privileged
  parties. The network path, any relay, and any other host are untrusted.
- **The sidecar socket is a local trust boundary.** The Rust sidecar exposes a
  Unix domain socket (0600, owned by the service user) that the orchestrator, the
  mac-app, and the app talk to. Anything that can open that socket is already
  local and authorized; the OS file permission is the gate. See
  `docs/specs/transport.md`.
- **The iroh link is an authenticated, encrypted boundary.** Traffic is
  end-to-end-encrypted QUIC, dialed by the Mac's public key. Every inbound frame
  the orchestrator sees is tagged with a verified peer NodeId by the sidecar, out
  of band. There are no bearer tokens; peer identity is the authorization.
- **The relay is an untrusted forwarder.** When two peers cannot punch a direct
  path, an optional relay forwards packets. It forwards ciphertext only and never
  holds a key, so a hostile or subpoenaed relay operator learns traffic timing and
  volume, nothing more.
- **The phone to Mac boundary carries audio when Mac transcription is on.** The
  phone uploads the microphone audio over the same authenticated, encrypted link
  as chat text, to a recognizer service that listens on loopback only, with the
  orchestrator as its only caller. The audio goes to the owner's own Mac and to no
  one else. Contact names are not sent with it. See `docs/specs/audio.md`
  section 12.
- **The model engine and the tool executors are inside the trust boundary.** The
  LLM, STT, and TTS run on the Mac. Mac-side tools execute in the orchestrator and
  never leave the Mac. Phone-side tools execute on the phone behind the OS
  permission model and the Shizuku bridge.

## 3. Adversaries and what they can and cannot do

Each adversary is paired with the control that bounds it. Controls are detailed
in section 4.

- **A passive network observer** on any hop between phone and Mac sees encrypted
  QUIC. They learn that two endpoints talk and roughly when. They do not learn the
  audio, the transcript, the reply, or the tool calls. Mitigated by end-to-end
  encryption.
- **An active network attacker** who can inject or redirect packets cannot
  impersonate a peer without its secret key, and cannot get the Mac to accept a
  connection from a NodeId that is not on the allowlist. Reachability is not
  trust: even in the opt-in directly-reachable posture, the single open UDP port
  is allowlist-gated. Mitigated by the public-key allowlist.
- **A hostile relay operator** forwards ciphertext only and is never a key holder,
  so they cannot read or forge content. Mitigated by the relay forwarding
  ciphertext only.
- **A third-party AI or cloud provider** is simply absent from the data path: no
  third-party provider ever receives the audio, the text, or the intent, because
  inference is self-hosted. This is a structural property, not a policy toggle.
- **A buggy or compromised client** that sends a tool call for a disabled or
  ungranted capability is refused twice: the Mac authority will not dispatch a
  non-callable tool, and the phone independently vetoes anything it believes is
  disabled or ungranted (defense in depth, see `docs/specs/tools.md`).
- **A thief with the physical phone** faces GrapheneOS at-rest encryption, the
  lock screen, and tight Storage and Contact Scopes that limit what any app,
  including sotto, can reach. High-risk tools still require per-use confirmation.
- **A thief with the physical Mac** (powered off, or seized while panic-locked)
  gets only ciphertext for the store's sensitive columns: message content,
  chat titles (a chat is titled from its first message, #396), tool-call
  arguments, project instructions, permission grants, and memory content. The
  key the paired phone supplies per session is held in RAM only and dropped on
  lock, so a box that is off or locked has no key on disk to open those
  fields. Encryption is column-level, not whole-store, so structural metadata
  stays plaintext (project names, message roles, tool names and risk
  tiers, timestamps); a thief learns that conversations and tools exist and when,
  not their content. Mitigated by the at-rest store encryption (section 4). The
  residual case (seized while a session is live and unlocked) is section 7.
- **A compromised Mac** now exposes raw speech (including the voice itself) for
  any turn captured while Mac transcription is on, not only the transcript. This
  raises what a Mac compromise yields. It adds no new party: no third party sees
  the audio. The Mac holds the audio in memory during the decode only and never
  writes it to disk or logs, so a compromise after the fact finds no recordings.
  Mitigated by the allowlist, the loopback-only service, and the ephemeral-audio
  rule (section 4). The owner turns the feature off in the phone's Settings, and
  the Mac-side service is opt-in.
- **Another app on the phone** cannot read sotto's audio (it is never written to
  storage) and is confined by GrapheneOS scopes and the sandbox.
- **An attacker on the public internet** finds no sotto endpoint to attack,
  because by default the Mac binds its services to loopback and exposes no public
  endpoint. There is no hosted control plane to compromise.

Out-of-scope adversaries are named in section 6.

## 4. The default-deny posture

Every axis starts closed. The user opens exactly and only what they choose, and
each grant maps to a concrete, revocable permission. This section enumerates the
posture axis by axis; each axis names its enforcing contract.

### Tools: off by default, two-tier exposure

Every tool is disabled on a fresh install. A tool becomes callable only when it is
policy-enabled for the current chat or project and the phone has actually granted
the backing OS permission. Disabled tools are injected into the prompt as a
visible-only catalog (name and one-line description), never as a callable schema,
so the model can point the user to the app but cannot invoke them. Enablement is
resolved narrowest-scope-wins and defaults to `false` when nothing is set. See
`docs/specs/tools.md` sections 2 and 4.

### Network: no public endpoint by default

The Mac's services bind to loopback. The only remote path in is the iroh link
through the sidecar. The relay posture is the default and exposes nothing
publicly. A directly-reachable posture (one allowlist-gated iroh UDP port, with a
firewall default-deny that allows only that one rate-limited port) is an explicit
opt-in, not the default. sotto never adds an internet-facing endpoint or a hosted
control plane. See `docs/specs/transport.md`.

### Authentication: allowlist, not reachability

Peers authenticate each other directly by public key. The Mac accepts a connection
only from a NodeId on its allowlist; there are no bearer tokens and no hosted key
broker. Being able to reach the Mac never means being trusted by it. Revoking a
peer is removing its NodeId from the allowlist. See `docs/specs/transport.md`.

### Audio: ephemeral

Audio is transcribed, acted on, and discarded. Only the rolling text context is
kept. The streamed dictation path never writes audio to disk, and the store keeps no
audio, so a later compromise of the store cannot recover past speech. The multipart
compatibility mode (OpenAI SDK and whisper.cpp callers, not the phone) may spool a
large part to a temp file that is closed at once. See `docs/specs/audio.md`.

On the Mac, the recognizer service decodes the uplink to PCM in memory and holds
it in memory only. It writes no audio file, no temporary file, and no log line
containing audio or transcript text (it logs counts, durations, and timings only).
The transcript reaches the store only as the chat turn text. A test on the service
asserts that no file under its working or temporary directories changes during a
request, and that no text is logged.

### Store at rest: client-side-encrypted, phone-held key

The canonical store's sensitive columns (message content, chat titles, tool-call
arguments, project instructions, permission grants, memory content, and the sync change-log
payload) can be encrypted at
rest with AES-256-GCM, off by default and armed by `SOTTO_STORE_ENCRYPTION`. The
key is never on the Mac's disk: the paired phone supplies it per session and the
Mac holds it in RAM only, so a powered-off or panic-locked box is ciphertext. A
panic (`POST /v1/lock`) drops the key and closes the store without a restart, and
fail-closed startup refuses to run against an absent store volume rather than
recreating an empty one. Because the vector embeddings are derived from plaintext,
memory recall stays off while encryption is on (it is off by default anyway). This
is what puts the store's data at rest beyond reach of root on a powered-off or
locked Mac, which perimeter and OS defenses cannot. See
`docs/specs/config-and-secrets.md` section 8.2 and `docs/specs/memory.md`. The
encrypted volume, dead-man cable, and OS panic script that can also trigger this
lock are operator machine-hardening, out of scope here (section 6).

### Confirmation: high-risk tools ask every time

Tools carry a risk tier (low, medium, high). High-risk tools (send SMS, place a
call, Shizuku toggles, location changes) require per-use confirmation on the phone
before they execute, and the default cannot be silently downgraded below
confirmation. The orchestrator computes `requires_confirmation` and the phone
honors it, and may be stricter. See `docs/specs/tools.md` section 5.

### Elevated actions: Shizuku, no root, verified boot stays locked

Elevated device actions go through the Shizuku bridge, which grants ADB-level APIs
without root. The GrapheneOS verified boot chain stays locked and the device is
never rooted. Every Shizuku-backed tool is high risk, is gated behind both the
policy toggle and the `shizuku: true` capability flag, and is off until the user
authorizes the bridge. See `docs/specs/tools.md` section 6.

### Secrets: referenced by path, never committed

Secrets (the iroh identity key) live in files referenced by path, with 0600
permissions, owned by the service user, and are never placed in `.env` or any
committed file. The `.env.example` carries only non-secret placeholders and safe
local defaults. See `docs/specs/config-and-secrets.md`.

### Phone: compartmentalized scopes

The app runs under GrapheneOS Storage and Contact Scopes, granting only what a
chosen tool needs and nothing more. A tool that has not been enabled, and whose
scope has not been granted, has no reach at all. See `docs/index.html` section 16.

## 5. Attack surface and mitigations

The full external attack surface, smallest first, with the control that covers it.

| Surface | Exposure | Control |
| --- | --- | --- |
| The iroh link | The only network hop between phone and Mac | End-to-end-encrypted QUIC, NodeId allowlist, no tokens. |
| The optional relay | Forwards fallback traffic | Ciphertext only, never a key holder; self-hostable. |
| The opt-in direct UDP port | One port, only if the direct posture is chosen | Allowlist-gated, firewall default-deny, rate-limited. |
| The sidecar socket | Local IPC on each device | 0600 Unix domain socket, owned by the service user. |
| The tool dispatch path | The model can request real actions | Two-tier exposure, per-use confirmation, phone veto. |
| The canonical store | Chats, projects, policy, memory, audit trail | Local to the Mac, reachable only over the authenticated link; sensitive columns are client-side-encrypted at rest with a phone-held, in-RAM key (off by default, `SOTTO_STORE_ENCRYPTION`), and a panic drops the key without a restart. |

There is intentionally no public HTTP endpoint, no hosted control plane, and no
system-VPN dependency to attack.

## 6. Non-goals and out of scope

sotto does not attempt to defend against these, and says so plainly so no one
assumes a guarantee that is not there.

- **Anonymizing general internet traffic.** The link is app-level and direct.
  Hiding a user's other traffic is a separate, optional concern (a commercial VPN
  the user may run and split-tunnel-exclude), not part of sotto.
- **A fully compromised endpoint OS, for data in use.** If an attacker already
  has code execution as the user on the phone or root on a running, unlocked Mac,
  they are inside the trust boundary for whatever is decrypted at that moment: the
  in-RAM session key and any in-flight turn. sotto relies on GrapheneOS and macOS
  to keep the endpoints intact. One thing this boundary no longer concedes is the
  store *at rest*: because the canonical store is client-side-encrypted with a
  phone-held, in-RAM key (section 4, `docs/specs/config-and-secrets.md` section
  8.2), root on a powered-off or panic-locked Mac reads only ciphertext, and a
  live panic drops the key without a restart. So "root on the Mac" is in scope for
  the store's data-at-rest confidentiality and out of scope for data in use.
- **Supply-chain compromise of the model weights or dependencies.** Pinned
  versions and reproducible deploys reduce this, but a backdoored dependency is
  outside this model.
- **A malicious operator.** The person who holds both devices' keys is trusted by
  definition; sotto protects the user, it does not defend against the user.
- **Traffic-analysis resistance.** A network observer or relay learns timing and
  volume metadata. sotto hides content, not the fact that a conversation occurred.

## 7. Residual risks

Known risks that remain even with every control in place.

- **Endpoint theft with a live session** bypasses at-rest protection for as long
  as the session stays open: an unlocked phone, or a running Mac whose in-RAM
  store key has not been dropped, still exposes decrypted data and any in-flight
  turn. Per-use confirmation on high-risk tools limits the blast radius, a panic
  lock (`POST /v1/lock`) drops the Mac's key immediately, and a lost device should
  be revoked from the allowlist.
- **Metadata leakage** to a relay or on-path observer (timing, volume, that two
  peers talk) is accepted, as noted in section 6.
- **Model behavior** is probabilistic. The two-tier exposure and confirmation
  gates bound what a mistaken or manipulated model can actually do, but prompt
  injection through tool output or context remains an active concern for the
  agent loop (`docs/specs/agent-loop.md`).
- **Key handling** is the user's responsibility. There is no hosted recovery, by
  design, so losing a secret key means re-pairing.
- **Operating-system swap on the Mac** can page the recognizer's memory, and so
  speech held in memory, to disk. That is the OS's write, not a sotto write, and
  sotto cannot prevent it. Encrypted swap (the macOS default) limits the exposure.
- **In-flight plaintext survives a panic.** The panic lock (drop the in-RAM key,
  close the store engines, refuse new turns) stops all *new* reads and writes, but a
  turn already in progress has already decrypted its context into RAM and cannot be
  scrubbed. Closing an engine does not interrupt a query already running on it
  either. The lock is the floor against future reads after seizure, not a guarantee
  that no plaintext survives the instant of panic.

## 8. Governing specs

Each control above is enforced by a lower-level contract. Trace a claim here to
its enforcing spec:

- `docs/specs/transport.md`: iroh transport, the sidecar socket, the NodeId
  allowlist, relay policy, and the reachable-is-not-trusted posture.
- `docs/specs/tools.md`: two-tier exposure, the risk-tier enum, per-use
  confirmation, the enablement policy store, and the phone veto.
- `docs/specs/config-and-secrets.md`: the secret-by-path rule, the loopback bind
  default, the non-secret `.env.example`, and the at-rest store encryption, key
  source, and panic lock (section 8.2).
- `docs/specs/audio.md`: the ephemeral-audio guarantee.
- `docs/specs/agent-loop.md`: the agent loop that dispatches tool calls.
- `docs/index.html` section 16: the design-level security and privacy posture
  this document implements.
