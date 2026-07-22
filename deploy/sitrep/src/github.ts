// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

// Everything the sitrep renders, pulled live from the GitHub API.
//
// This is the port of the queries in .claude/sitrep/sitrep.sh. The bucket rules
// deliberately mirror automation/next_issue.py so the dashboard classifies work
// the same way the engine that does the work does.

export interface Env {
  GH_TOKEN: string
  GH_REPO: string
  ACCESS_TEAM: string
  ACCESS_AUD: string
  /** Local development escape hatch, honored only on localhost. */
  DEV_BYPASS_ACCESS?: string
}

export interface Label {
  name: string
}

export interface Issue {
  number: number
  title: string
  state: string
  body?: string | null
  labels: Label[]
  milestone?: { title: string } | null
  pull_request?: unknown
  sub_issues_summary?: { total: number; completed: number }
}

export interface Milestone {
  number: number
  title: string
  state: string
  open_issues: number
  closed_issues: number
}

export interface Runner {
  name: string
  status: string
  busy: boolean
}

export interface PullRequest {
  number: number
  title: string
  isDraft: boolean
  reviewDecision: string | null
  rollup: string | null
}

export interface MergedPr {
  number: number
  title: string
  mergedAt: string
}

export type Bucket = 'closed' | 'done' | 'prog' | 'ready' | 'block' | 'human'

export interface Breakdown {
  closed: number
  done: number
  prog: number
  ready: number
  block: number
  human: number
}

export interface Sitrep {
  version: string
  state: Record<string, unknown>
  milestones: Milestone[]
  buckets: Record<string, Breakdown>
  issues: Issue[]
  epics: Issue[]
  runners: Runner[]
  runnersError: string | null
  prs: PullRequest[]
  merged: MergedPr[]
  generated: string
}

const API = 'https://api.github.com'

function headers(env: Env): Record<string, string> {
  return {
    authorization: `Bearer ${env.GH_TOKEN}`,
    accept: 'application/vnd.github+json',
    'x-github-api-version': '2022-11-28',
    'user-agent': 'sotto-sitrep-worker',
  }
}

async function rest<T>(env: Env, path: string): Promise<T> {
  const response = await fetch(`${API}${path}`, { headers: headers(env) })
  if (!response.ok) {
    throw new Error(`GitHub ${path}: HTTP ${response.status} ${await response.text()}`)
  }
  return (await response.json()) as T
}

/** All issues, open and closed. The REST issues endpoint also returns pull
 *  requests, which are not work items, so they are dropped. */
async function allIssues(env: Env): Promise<Issue[]> {
  const out: Issue[] = []
  for (let page = 1; page <= 8; page++) {
    const batch = await rest<Issue[]>(
      env,
      `/repos/${env.GH_REPO}/issues?state=all&per_page=100&page=${page}`,
    )
    out.push(...batch.filter((it) => !it.pull_request))
    if (batch.length < 100) break
  }
  return out
}

async function graphql<T>(env: Env, query: string): Promise<T> {
  const response = await fetch(`${API}/graphql`, {
    method: 'POST',
    headers: { ...headers(env), 'content-type': 'application/json' },
    body: JSON.stringify({ query }),
  })
  if (!response.ok) throw new Error(`GitHub GraphQL: HTTP ${response.status}`)
  const body = (await response.json()) as { data?: T; errors?: { message: string }[] }
  if (body.errors?.length) throw new Error(`GitHub GraphQL: ${body.errors[0].message}`)
  return body.data as T
}

async function contents(env: Env, path: string): Promise<string> {
  const file = await rest<{ content: string; encoding: string }>(
    env,
    `/repos/${env.GH_REPO}/contents/${path}?ref=main`,
  )
  if (file.encoding !== 'base64') return ''
  return atob(file.content.replace(/\n/g, ''))
}

const names = (issue: Issue): string[] => issue.labels.map((l) => l.name)
const isEpic = (issue: Issue): boolean => names(issue).includes('epic')
const milestoneOf = (issue: Issue): string => issue.milestone?.title ?? ''

/** Dependencies exactly as automation/next_issue.py parses them: a "## Depends
 *  on" section plus any line that starts with "depends on". That script also
 *  falls back to issue comments; one request per issue is too slow here, so an
 *  issue whose only dependency lives in a comment counts as ready unless it also
 *  carries the blocked label. */
function deps(issue: Issue): number[] {
  const body = issue.body ?? ''
  let text = ''
  if (body.includes('## Depends on')) {
    text += body.split('## Depends on')[1].split('\n## ')[0]
  }
  for (const line of body.split('\n')) {
    if (/^\s*depends on/i.test(line)) text += ` ${line}`
  }
  const found = [...text.matchAll(/#(\d+)/g)].map((m) => Number(m[1]))
  return [...new Set(found)].filter((n) => n !== issue.number)
}

function bucketFor(issue: Issue, index: Map<number, Issue>): Exclude<Bucket, 'closed'> {
  const label = names(issue)
  if (label.includes('status:done')) return 'done'
  if (label.includes('status:in-progress')) return 'prog'
  if (
    label.includes('status:needs-human') ||
    label.includes('test:hardware') ||
    label.includes('test:manual')
  ) {
    return 'human'
  }
  if (label.includes('blocked')) return 'block'
  const unmet = deps(issue).filter((n) => {
    const dep = index.get(n)
    if (!dep) return true
    return dep.state.toUpperCase() !== 'CLOSED' && !names(dep).includes('status:done')
  })
  return unmet.length > 0 ? 'block' : 'ready'
}

/** Per-milestone counts of every issue that is work. Epics are trackers, not
 *  work (next_issue.py skips them), so they are left out of the totals. */
export function computeBuckets(issues: Issue[]): Record<string, Breakdown> {
  const index = new Map(issues.map((it) => [it.number, it]))
  const out: Record<string, Breakdown> = {}
  const blank = (): Breakdown => ({ closed: 0, done: 0, prog: 0, ready: 0, block: 0, human: 0 })
  for (const issue of issues) {
    if (isEpic(issue)) continue
    const key = milestoneOf(issue)
    out[key] ??= blank()
    if (issue.state.toUpperCase() === 'CLOSED') out[key].closed++
    else out[key][bucketFor(issue, index)]++
  }
  return out
}

export async function collect(env: Env): Promise<Sitrep> {
  const [milestones, issues, version, stateRaw, prData] = await Promise.all([
    rest<Milestone[]>(env, `/repos/${env.GH_REPO}/milestones?state=all&per_page=100`),
    allIssues(env),
    contents(env, 'VERSION').catch(() => '?'),
    contents(env, 'automation/STATE.json').catch(() => '{}'),
    graphql<{
      repository: {
        pullRequests: {
          nodes: {
            number: number
            title: string
            isDraft: boolean
            reviewDecision: string | null
            commits: { nodes: { commit: { statusCheckRollup: { state: string } | null } }[] }
          }[]
        }
        merged: { nodes: { number: number; title: string; mergedAt: string }[] }
      }
    }>(
      env,
      `{ repository(owner: "${env.GH_REPO.split('/')[0]}", name: "${env.GH_REPO.split('/')[1]}") {
          pullRequests(states: OPEN, first: 30, orderBy: {field: UPDATED_AT, direction: DESC}) {
            nodes { number title isDraft reviewDecision
              commits(last: 1) { nodes { commit { statusCheckRollup { state } } } } } }
          merged: pullRequests(states: MERGED, first: 8, orderBy: {field: UPDATED_AT, direction: DESC}) {
            nodes { number title mergedAt } } } }`,
    ),
  ])

  // The runner list needs administration:read. A token without it should degrade
  // to "unavailable" rather than take the whole page down.
  let runners: Runner[] = []
  let runnersError: string | null = null
  try {
    const body = await rest<{ runners: Runner[] }>(env, `/repos/${env.GH_REPO}/actions/runners`)
    runners = body.runners ?? []
  } catch (error) {
    runnersError = error instanceof Error ? error.message : String(error)
  }

  let state: Record<string, unknown> = {}
  try {
    state = JSON.parse(stateRaw) as Record<string, unknown>
  } catch {
    state = {}
  }

  return {
    version: version.trim() || '?',
    state,
    milestones,
    buckets: computeBuckets(issues),
    issues: issues.filter((it) => it.state.toUpperCase() === 'OPEN'),
    epics: issues.filter((it) => it.state.toUpperCase() === 'OPEN' && isEpic(it)),
    runners,
    runnersError,
    prs: prData.repository.pullRequests.nodes.map((pr) => ({
      number: pr.number,
      title: pr.title,
      isDraft: pr.isDraft,
      reviewDecision: pr.reviewDecision,
      rollup: pr.commits.nodes[0]?.commit.statusCheckRollup?.state ?? null,
    })),
    merged: prData.repository.merged.nodes,
    generated: new Date().toISOString(),
  }
}

export { isEpic, names as labelNames, milestoneOf, bucketFor }
