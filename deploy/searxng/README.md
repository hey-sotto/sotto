# SearXNG for web search

sotto's `web_search` tool queries a SearXNG instance you run. This directory is that
instance: a pinned container, bound to loopback only, running five engines.

| Engine | Why |
| --- | --- |
| DuckDuckGo, Brave, Mojeek | Private general web search. No Google, no Bing. |
| Wikipedia | Infobox summaries for "who/what is" questions. |
| Open-Meteo (`openmeteo`) | Current weather and a short forecast, no API key. |

Nothing here is reachable from the network: the one published port is
`127.0.0.1:8888`, and the instance is not a public instance. The orchestrator and
SearXNG must run on the same Mac. SearXNG's outgoing queries use the Mac's normal
network route, so they leave through your VPN when it is on.

## Files

| File | Role |
| --- | --- |
| `compose.yml` | The service. Image pinned by exact tag (never `latest`), loopback port, read-only settings mount. |
| `settings.yml` | Engines, JSON output, no limiter, secret taken from the environment. |
| `searxng.env` | **You create this.** Holds `SEARXNG_SECRET`. Git-ignored. |

## Start it on the mini

```bash
cd deploy/searxng
# One time: the secret SearXNG signs its cookies with. Never commit this file.
printf 'SEARXNG_SECRET=%s\n' "$(openssl rand -hex 32)" > searxng.env
chmod 600 searxng.env
docker compose up -d
```

Check it:

```bash
# A plain search returns JSON results.
curl -s 'http://127.0.0.1:8888/search?q=iroh+quic&format=json' | head -c 400

# The weather engine takes a bare place name and returns an "answers" entry.
curl -s 'http://127.0.0.1:8888/search?q=Lisbon&format=json&engines=openmeteo' | head -c 600
```

Then point the orchestrator at it. In `deploy/mac-mini/sotto-mini.env` set
`SOTTO_SEARXNG_URL=http://127.0.0.1:8888` and re-run `deploy/mac-mini/install.sh`
(or, in the Mac app, fill the "Web search (SearXNG URL)" setting). Ask the phone "what is
the weather in Lisbon today" to confirm the end to end path.

The Mac app also looks for this instance on `127.0.0.1:8888`. When its "Web search
(SearXNG URL)" setting is empty and a search answers there, the app fills the setting in.
A URL already set is kept. Restart the orchestrator (Services > Orchestrator) afterward so
it picks the URL up. If you set `SOTTO_SEARXNG_URL` in the plist by hand, also set the app's
Web search setting, or the next plist write drops it.

## How weather works

The Open-Meteo engine geocodes the whole query string, and its geocoder resolves
only a bare place name: `Lisbon` and `Lisbon, Portugal` work, `weather in Lisbon
today` and `Lisbon Portugal` return nothing. The engine is also in SearXNG's
`weather` category, so a general search never calls it. The orchestrator therefore
detects a weather question, strips the framing words, and sends a request for just
the place with `engines=openmeteo`, retrying with a comma before the last word and
then without it. Do not test weather with `q=weather+lisbon`; it will return no
answer by design.

SearXNG stamps forecast hours with the container's naive local time. `compose.yml`
pins `TZ=UTC` and the orchestrator converts each hour to the place's time zone.
Changing that variable shifts every forecast time.

`SearxngBackend` returns SearXNG's `answers` and `infoboxes` first, then the ordinary
results, capped at the tool's `max_results`.

## Notes

- The container runs as uid 977 (`searxng`) with every capability dropped. The image
  runs as root by default and never drops privileges, and root without capabilities
  cannot write the `searxng`-owned cache volume.
- Mojeek ships inactive upstream because its bot check needs a proof of work.
  `settings.yml` switches it on; it answered within the 3 s limit when tested.
- Which engines answer depends on your egress IP. Through the Datacamp VPN exit used
  when this was built, only Mojeek returned results (DuckDuckGo 403, Wikipedia 429,
  Brave's parser crashing). Check `unresponsive_engines` in the JSON when results look
  thin.
- To update, change the tag in `compose.yml` to a release at least two weeks old,
  then `docker compose pull && docker compose up -d`. `compose.yml` hardcodes the
  image's `searxng` user as `977:977`, so first check the new image still uses it:
  `docker run --rm --entrypoint id searxng/searxng:<new tag> searxng`. If the uid or
  gid differs, update `user:` to match or the cache volume becomes unwritable.
- The fixtures in `server/orchestrator/tests/fixtures/` (`searxng_weather.json` for
  Lisbon, `searxng_weather_tokyo.json` for Tokyo) are real
  `q=<place>&format=json&engines=openmeteo` responses captured from this image on
  2026-10-30.
