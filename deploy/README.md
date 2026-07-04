# deploy

Deployment variants that differ from the default Mac path.

- [`compose.linux-nvidia.yml`](compose.linux-nvidia.yml): the full in-container GPU stack for a Linux host with an NVIDIA card. Everything, including Ollama, runs in containers. Requires the NVIDIA Container Toolkit.

  ```bash
  docker compose -f deploy/compose.linux-nvidia.yml up
  ```

The default Mac path (host-native Ollama plus containerized non-GPU services) lives
in [`../server/docker-compose.yml`](../server/docker-compose.yml). The best-experience
Mac path is the menu-bar app in [`../mac-app/`](../mac-app/). See
https://sotto.doyled-it.com for the reasoning behind the split.

For the full clean-machine walkthrough of either path (prerequisites, configuration,
pulling the models, verifying the server, pairing the phone), see
[`../docs/quickstart.md`](../docs/quickstart.md).

## The iroh relay

The iroh link is direct peer-to-peer. A relay is only a fallback: it is used when
two peers cannot punch a direct path, and even then it forwards their already
encrypted QUIC packets. You have two options, and both are safe.

### Option A: the free n0 community relay (zero config)

Leave `SOTTO_IROH_RELAY_URL` empty. The sidecar then uses the default n0 community
relays, so pairing and off-LAN connectivity work out of the box with nothing to
run. This is the fastest way to get started. It is safe because a relay only ever
sees ciphertext (see the invariant below).

### Option B: the self-hosted relay (own the fallback path)

Run the relay from the `compose.linux-nvidia.yml` stack so that all fallback
traffic stays on infrastructure you own:

```bash
docker compose -f deploy/compose.linux-nvidia.yml up -d relay
```

The service runs the upstream `iroh-relay` image pinned to the same iroh version
the sidecar pins (transport.md section 10). By default it starts in `--dev` mode
(plain HTTP on port 3340) so it is reachable with zero TLS setup; its state (the
ACME certificate cache and any config) persists on the `relay-data` named volume.
For a public relay, drop `--dev`, mount a config file that enables TLS/ACME for
your domain, and publish 443 instead of 3340.

Then point the sidecar at your relay. In `server/.env`:

```bash
SOTTO_IROH_RELAY_URL=https://relay.example.com
```

or, in the sidecar TOML config (config-and-secrets.md section 4.6, transport.md
section 6.2):

```toml
[relay]
mode = "custom"                    # "default" | "custom" | "disabled"
url  = "https://relay.example.com" # required when mode = "custom"
```

`mode = "default"` (an empty `SOTTO_IROH_RELAY_URL`) is Option A; `mode = "custom"`
requires a non-empty `url` and is Option B; `mode = "disabled"` forces a
direct-only link with no relay fallback at all. The relay URL is not secret
(config-and-secrets.md section 5), so it lives in `.env`, not in a secret store.

### The relay never weakens the no-public-endpoint invariant

A relay does not give any third party a way in. It forwards ciphertext only, holds
no node secret key, and so cannot decrypt traffic or impersonate either peer
(transport.md section 6.3). The Mac reaches the relay over an outbound,
Mac-initiated connection that it holds open; there is no inbound listening port on
a public interface, nothing to port-forward, and nothing to scan. "Reachable from
anywhere" and "no public endpoint" coexist because reachability is brokered by that
outbound relay connection and every connection is still gated by the NodeId
allowlist, whether it rides the relay or a direct path.
