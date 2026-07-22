// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

// Cloudflare Access JWT verification.
//
// The Worker does not trust the network path: even though the Access
// application sits in front of it, the assertion is verified here against the
// team's public keys and the application's audience tag. A request that reaches
// the Worker some other way (a direct workers.dev hit, a misconfigured route)
// is rejected the same way an unauthenticated browser is.

interface Jwk {
  kid: string
  kty: string
  alg?: string
  use?: string
  n: string
  e: string
}

const decoder = new TextDecoder()

function base64UrlToBytes(value: string): Uint8Array {
  const padded = value.replace(/-/g, '+').replace(/_/g, '/')
  const binary = atob(padded + '='.repeat((4 - (padded.length % 4)) % 4))
  const bytes = new Uint8Array(binary.length)
  for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i)
  return bytes
}

function decodeSegment(segment: string): Record<string, unknown> {
  return JSON.parse(decoder.decode(base64UrlToBytes(segment)))
}

let keyCache: { team: string; fetchedAt: number; keys: Jwk[] } | null = null

async function fetchKeys(team: string): Promise<Jwk[]> {
  const fresh = keyCache && keyCache.team === team && Date.now() - keyCache.fetchedAt < 3_600_000
  if (fresh && keyCache) return keyCache.keys
  const response = await fetch(`https://${team}.cloudflareaccess.com/cdn-cgi/access/certs`)
  if (!response.ok) throw new Error(`Access certs: HTTP ${response.status}`)
  const body = (await response.json()) as { keys: Jwk[] }
  keyCache = { team, fetchedAt: Date.now(), keys: body.keys ?? [] }
  return keyCache.keys
}

/** The identity Access asserted, or a reason the request is not authenticated. */
export type AccessResult = { ok: true; email: string } | { ok: false; reason: string }

export async function verifyAccess(
  request: Request,
  team: string,
  aud: string,
): Promise<AccessResult> {
  if (!team || !aud) {
    return { ok: false, reason: 'Cloudflare Access is not configured for this Worker' }
  }

  const cookie = request.headers.get('cookie') ?? ''
  const fromCookie = /(?:^|;\s*)CF_Authorization=([^;]+)/.exec(cookie)?.[1]
  const token = request.headers.get('cf-access-jwt-assertion') ?? fromCookie
  if (!token) return { ok: false, reason: 'no Access assertion on the request' }

  const parts = token.split('.')
  if (parts.length !== 3) return { ok: false, reason: 'malformed Access assertion' }

  let header: Record<string, unknown>
  let payload: Record<string, unknown>
  try {
    header = decodeSegment(parts[0])
    payload = decodeSegment(parts[1])
  } catch {
    return { ok: false, reason: 'unreadable Access assertion' }
  }

  const keys = await fetchKeys(team)
  const jwk = keys.find((k) => k.kid === header.kid)
  if (!jwk) return { ok: false, reason: 'Access assertion signed by an unknown key' }

  const key = await crypto.subtle.importKey(
    'jwk',
    { kty: jwk.kty, n: jwk.n, e: jwk.e, alg: 'RS256', ext: true },
    { name: 'RSASSA-PKCS1-v1_5', hash: 'SHA-256' },
    false,
    ['verify'],
  )
  const signed = new TextEncoder().encode(`${parts[0]}.${parts[1]}`)
  const valid = await crypto.subtle.verify(
    'RSASSA-PKCS1-v1_5',
    key,
    base64UrlToBytes(parts[2]),
    signed,
  )
  if (!valid) return { ok: false, reason: 'Access assertion failed signature verification' }

  const now = Math.floor(Date.now() / 1000)
  if (typeof payload.exp === 'number' && payload.exp < now) {
    return { ok: false, reason: 'Access assertion expired' }
  }
  if (typeof payload.nbf === 'number' && payload.nbf > now + 60) {
    return { ok: false, reason: 'Access assertion is not yet valid' }
  }
  const audiences = Array.isArray(payload.aud) ? payload.aud : [payload.aud]
  if (!audiences.includes(aud)) {
    return { ok: false, reason: 'Access assertion is for a different application' }
  }
  const issuer = String(payload.iss ?? '')
  if (issuer !== `https://${team}.cloudflareaccess.com`) {
    return { ok: false, reason: 'Access assertion has an unexpected issuer' }
  }

  return { ok: true, email: String(payload.email ?? 'authenticated') }
}
