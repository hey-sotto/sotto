# Sitrep Worker

The live sotto situation report at **https://sitrep.doyled-it.com**, rendered per
request from the GitHub API. It is the hosted twin of the local generator in
`.claude/sitrep/sitrep.sh`: same data, same classification rules, same dashboard,
but it updates on refresh instead of when someone runs the script.

## Why a Worker and not GitHub Pages

`sotto.doyled-it.com` is GitHub Pages, and Pages is world-readable even though
this repository is private (see the gotcha in `CLAUDE.md`). This page renders the
entire backlog: every issue title, the engine state, the runner fleet, what is
blocked and what is waiting on a human. Publishing that to an unauthenticated URL
would hand out the roadmap.

So the page lives on a Worker behind Cloudflare Access instead. The GitHub token
stays server-side as a Worker secret, and the Worker verifies the Access
assertion itself rather than trusting that a request arriving on the route must
have passed through the Access application.

**It fails closed.** With `ACCESS_TEAM` or `ACCESS_AUD` unset, every request gets
a 403 that contains no repository data.

## Layout

| File | What it does |
| --- | --- |
| `src/index.ts` | Request handling, the 60 second shared cache, fail-closed auth |
| `src/access.ts` | Cloudflare Access JWT verification (RS256 against the team JWKS, checks `aud`, `iss`, `exp`) |
| `src/github.ts` | Every API query, plus the bucket rules |
| `src/render.ts` | The dashboard markup |
| `src/styles.css` | Lifted verbatim from the local generator so both stay identical |

## Bucket rules

The milestone bars classify work the same way `automation/next_issue.py` does, so
the dashboard and the engine never disagree about what is ready:

| Bucket | Meaning |
| --- | --- |
| closed | merged and on `main` |
| done | `status:done`: merged into `milestone/phase-N`, waiting on the promotion |
| prog | `status:in-progress` |
| human | `status:needs-human`, `test:hardware`, `test:manual` |
| block | the `blocked` label, or a `Depends on #N` reference to an issue that is neither closed nor `status:done` |
| ready | everything else: the engine could pick it up now |

Epics are trackers rather than work, so they are excluded from the totals, which
is why a milestone's total here can differ from GitHub's own issue count.

One difference from `next_issue.py`: that script also reads issue *comments* for
dependencies. One request per issue is too slow for a page load, so an issue
whose only dependency lives in a comment shows as ready here unless it also
carries the `blocked` label.

## Why one subdomain level

`sitrep.sotto.doyled-it.com` was tried and does not work. DNS is fine, TLS is
not: Cloudflare's free Universal SSL certificate covers the apex and exactly one
label (`doyled-it.com` and `*.doyled-it.com`), so a second-level name has no
certificate and the handshake fails outright:

```
sitrep.doyled-it.com        subject: CN=doyled-it.com   ->  200
sitrep.sotto.doyled-it.com  sslv3 alert handshake failure
```

Serving a deeper name needs Advanced Certificate Manager or Total TLS (paid), so
the Worker stays one level deep. Every other Worker on this zone (`codex`,
`ratchet`, `turas`, `jsandtonic`) is one level deep for the same reason.

## Setup

1. **GitHub token.** A fine-grained PAT on this repository with read access to
   Contents, Issues, Pull requests, Metadata, Actions, and Administration. Actions
   read powers the per-PR CI dots (the Checks API would be the natural source but
   its permission is GitHub-App-only, unavailable to a PAT); Administration read is
   only for the self-hosted runner list. Without either, that piece degrades (a
   neutral CI dot / an "unavailable" runner card) and the rest of the page renders.

   ```bash
   cd deploy/sitrep
   npx wrangler secret put GH_TOKEN
   ```

2. **Cloudflare Access application** over `sitrep.doyled-it.com`, with a policy
   that allows your email and nothing else. Copy the application's **Audience
   (AUD) tag** and your **team domain** (the `<team>` in
   `<team>.cloudflareaccess.com`).

3. **Point the Worker at that application.** The team domain, the audience tag and
   the Cloudflare account id are not stored in this repository. For the CI deploy,
   set three repository variables (not secrets): `CLOUDFLARE_ACCOUNT_ID`,
   `SITREP_ACCESS_TEAM` (the `<team>`) and `SITREP_ACCESS_AUD` (the audience tag).
   The workflow fails with a clear error when one is empty. For a deploy by hand:

   ```bash
   export CLOUDFLARE_ACCOUNT_ID=<account id>
   npx wrangler deploy --var ACCESS_TEAM:<team> --var ACCESS_AUD:<audience tag>
   ```

## Local development

```bash
cp .dev.vars.example .dev.vars   # fill in GH_TOKEN
npx wrangler dev
```

`DEV_BYPASS_ACCESS=true` in `.dev.vars` skips Access verification so the page
renders locally. It is gated on the absence of the `cf-ray` header, which
Cloudflare stamps on every request it proxies and a client cannot strip, so the
bypass is unreachable in production. Do not set it as a deployed variable
regardless. Note that `wrangler dev` simulates the configured custom domain, so
the request hostname is `sitrep.doyled-it.com` even locally: hostname is not a
usable signal for "am I in development".

## Operating

```bash
npx wrangler tail            # live logs
npx wrangler deploy          # ship a change
npx wrangler versions list   # and `wrangler rollback` if a deploy goes wrong
```

Responses are `no-store` so no browser or intermediary keeps a copy of a private
page. The Worker keeps one shared 60 second entry in the edge cache, since the
data is identical for every authorized viewer and a refresh loop should not
hammer the GitHub API. Append `?fresh=1` to bypass it.
