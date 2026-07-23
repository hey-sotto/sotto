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

interface RawPull {
  number: number
  title: string
  draft: boolean
  merged_at: string | null
  head: { sha: string }
}

interface WorkflowRun {
  workflow_id: number
  run_number: number
  status: string
  conclusion: string | null
}

/** Collapse the CI runs on a commit into one state that render.ts understands:
 *  any failure is red, otherwise anything still running is pending, else green. */
function rollupState(runs: { status: string; conclusion: string | null }[]): string | null {
  if (runs.length === 0) return null
  const failed = ['failure', 'timed_out', 'cancelled', 'action_required', 'startup_failure']
  if (runs.some((r) => failed.includes(r.conclusion ?? ''))) return 'FAILURE'
  if (runs.some((r) => r.status !== 'completed')) return 'PENDING'
  return 'SUCCESS'
}

/** The CI state of a commit, from the Actions API. The Checks API would be the
 *  natural source, but its "Checks" permission is GitHub-App-only and cannot be
 *  granted to a fine-grained PAT, so the call 403s with no fix. Sotto's CI is
 *  entirely GitHub Actions, so the workflow runs for the head SHA are the same
 *  signal and need only "Actions" read, which a fine-grained token can hold.
 *  A re-run adds another record per workflow, so keep the latest per workflow
 *  before the rollup. Returns null (neutral dot) if the token lacks Actions read. */
async function ciRollup(env: Env, sha: string): Promise<string | null> {
  try {
    const body = await rest<{ workflow_runs: WorkflowRun[] }>(
      env,
      `/repos/${env.GH_REPO}/actions/runs?head_sha=${sha}&per_page=100`,
    )
    const latest = new Map<number, WorkflowRun>()
    for (const run of body.workflow_runs) {
      const seen = latest.get(run.workflow_id)
      if (!seen || run.run_number > seen.run_number) latest.set(run.workflow_id, run)
    }
    return rollupState([...latest.values()])
  } catch {
    return null
  }
}

/** Open PRs with their CI rollup, and the most recently merged PRs. REST only:
 *  GitHub's GraphQL endpoint rejects fine-grained PATs with a 401, and a
 *  read-only dashboard token should be fine-grained. */
async function collectPulls(env: Env): Promise<{ prs: PullRequest[]; merged: MergedPr[] }> {
  const open = await rest<RawPull[]>(
    env,
    `/repos/${env.GH_REPO}/pulls?state=open&per_page=30&sort=updated&direction=desc`,
  )
  const prs = await Promise.all(
    open.map(async (pr): Promise<PullRequest> => ({
      number: pr.number,
      title: pr.title,
      isDraft: pr.draft,
      reviewDecision: null,
      rollup: await ciRollup(env, pr.head.sha),
    })),
  )

  const closed = await rest<RawPull[]>(
    env,
    `/repos/${env.GH_REPO}/pulls?state=closed&per_page=20&sort=updated&direction=desc`,
  )
  const merged = closed
    .filter((pr) => pr.merged_at)
    .sort((a, b) => Date.parse(b.merged_at as string) - Date.parse(a.merged_at as string))
    .slice(0, 8)
    .map((pr) => ({ number: pr.number, title: pr.title, mergedAt: pr.merged_at as string }))

  return { prs, merged }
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
    collectPulls(env),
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
    prs: prData.prs,
    merged: prData.merged,
    generated: new Date().toISOString(),
  }
}

export { isEpic, names as labelNames, milestoneOf, bucketFor }
