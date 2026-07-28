// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

// sitrep.doyled-it.com: the Sotto situation report, live on every refresh.
//
// The repository is private and this page renders its entire backlog, so the
// Worker fails closed. Every request must carry a Cloudflare Access assertion
// that verifies against the configured team and application audience; without
// ACCESS_TEAM and ACCESS_AUD set, nobody gets in.

import { verifyAccess } from './access'
import { collect, type Env } from './github'
import { renderDenied, renderSitrep } from './render'

const CACHE_SECONDS = 60

export default {
  async fetch(request: Request, env: Env, ctx: ExecutionContext): Promise<Response> {
    const url = new URL(request.url)

    if (url.pathname === '/healthz') {
      return new Response('ok\n', { headers: { 'content-type': 'text/plain' } })
    }

    // Local development only. The guard is the absence of cf-ray, which
    // Cloudflare stamps on every request it proxies to this Worker and which a
    // client cannot strip: a real edge request always has one, so this branch is
    // unreachable in production even if DEV_BYPASS_ACCESS were somehow set
    // there. Hostname is no use here, since wrangler dev simulates the
    // configured custom domain.
    const offEdge = request.headers.get('cf-ray') === null
    const access =
      offEdge && env.DEV_BYPASS_ACCESS === 'true'
        ? ({ ok: true, email: 'local dev' } as const)
        : await verifyAccess(request, env.ACCESS_TEAM, env.ACCESS_AUD)
    if (!access.ok) {
      return new Response(
        renderDenied(access.reason, Boolean(env.ACCESS_TEAM && env.ACCESS_AUD)),
        {
          status: 403,
          headers: { 'content-type': 'text/html; charset=utf-8', 'cache-control': 'no-store' },
        },
      )
    }

    // One shared cache entry: the data is identical for every authorized viewer,
    // and a refresh loop should not hammer the GitHub API. ?fresh=1 bypasses it.
    const cacheKey = new Request(`${url.origin}/__sitrep`, { method: 'GET' })
    const cache = caches.default
    if (url.searchParams.get('fresh') !== '1') {
      const hit = await cache.match(cacheKey)
      if (hit) {
        const body = await hit.text()
        return new Response(body, {
          headers: { 'content-type': 'text/html; charset=utf-8', 'cache-control': 'no-store' },
        })
      }
    }

    let html: string
    try {
      html = renderSitrep(await collect(env), access.email)
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error)
      return new Response(renderDenied(`could not reach GitHub: ${message}`, true), {
        status: 502,
        headers: { 'content-type': 'text/html; charset=utf-8', 'cache-control': 'no-store' },
      })
    }

    ctx.waitUntil(
      cache.put(
        cacheKey,
        new Response(html, {
          headers: {
            'content-type': 'text/html; charset=utf-8',
            'cache-control': `max-age=${CACHE_SECONDS}`,
          },
        }),
      ),
    )

    // Never let the browser or an intermediary hold a copy of a private page.
    return new Response(html, {
      headers: { 'content-type': 'text/html; charset=utf-8', 'cache-control': 'no-store' },
    })
  },
} satisfies ExportedHandler<Env>
