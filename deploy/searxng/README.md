# SearXNG for web search

Sotto's `web_search` tool queries a SearXNG instance you run. This directory is that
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
(or, in the Mac app, fill the Settings "SearXNG URL" field). Ask the phone "what is
the weather in Lisbon today" to confirm the end to end path.

## How weather works

The Open-Meteo engine geocodes the whole query string, and its geocoder resolves
only a bare place name: `Lisbon` and `Lisbon, Portugal` work, `weather in Lisbon
today` returns nothing. The engine is also in SearXNG's `weather` category, so a
general search never calls it. The orchestrator therefore detects a weather question,
strips the framing words, and sends a second request for just the place with
`engines=openmeteo`. Do not test weather with `q=weather+lisbon`; it will return no
answer by design.

`SearxngBackend` returns SearXNG's `answers` and `infoboxes` first, then the ordinary
results, capped at the tool's `max_results`.

## Notes

- Mojeek ships inactive upstream because its bot check needs a proof of work.
  `settings.yml` switches it on. If its queries are slow or time out
  (`outgoing.request_timeout` is 3 s), SearXNG simply drops that engine from the
  response; remove it from `keep_only` if you would rather not pay for it.
- To update, change the tag in `compose.yml` to a release at least two weeks old,
  then `docker compose pull && docker compose up -d`.
- The recorded fixture `server/orchestrator/tests/fixtures/searxng_weather.json` was
  written by hand from SearXNG's source, not captured from a running instance:
  `searx/engines/open_meteo.py` (what the engine emits), `searx/result_types/answer.py`
  and `searx/weather.py` (the `WeatherAnswer` and unit structs), and
  `searx/webutils.py` `get_json_response` (how answers are serialized). Replace it
  with a real capture (`curl ... > searxng_weather.json`) when the stack first runs.
