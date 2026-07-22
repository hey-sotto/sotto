// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

// The dashboard itself. Same markup and Sotto styling as the local generator in
// .claude/sitrep/sitrep.sh, rendered per request from live data.

import styles from './styles.css'
import { isEpic, labelNames, milestoneOf, type Breakdown, type Issue, type Sitrep } from './github'

const esc = (value: string): string =>
  value.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;')

function relative(iso: string): string {
  const delta = Math.floor((Date.now() - Date.parse(iso)) / 1000)
  if (!Number.isFinite(delta)) return 'unknown'
  if (delta < 90) return `${delta}s ago`
  if (delta < 5400) return `${Math.floor(delta / 60)}m ago`
  if (delta < 172800) return `${Math.floor(delta / 3600)}h ago`
  return `${Math.floor(delta / 86400)}d ago`
}

const blank: Breakdown = { closed: 0, done: 0, prog: 0, ready: 0, block: 0, human: 0 }

function milestoneRows(data: Sitrep): string {
  return [...data.milestones]
    .sort((a, b) => a.number - b.number)
    .map((ms) => {
      const b = data.buckets[ms.title] ?? blank
      const total = b.closed + b.done + b.prog + b.ready + b.block + b.human
      const pct = (value: number): number => (total > 0 ? (100 * value) / total : 0)
      const seg = (cls: string, value: number, label: string): string =>
        value > 0
          ? `<i class="${cls}" style="width:${pct(value)}%" title="${value} ${label}"></i>`
          : ''
      const cnt = (cls: string, value: number, label: string): string =>
        value > 0 ? `<span class="bd ${cls}">${value} ${label}</span>` : ''
      const short = ms.title.split(':')[0]
      const shut = ms.state === 'closed'
      const promote = !shut && b.done > 0 && b.closed + b.done === total
      const stale = !shut && total > 0 && b.closed === total
      const tag = promote
        ? '<span class="promo">promote</span>'
        : stale
          ? '<span class="promo shut">close milestone</span>'
          : ''
      const remaining = total - b.closed - b.done
      const breakdown =
        remaining > 0
          ? `<div class="break">${cnt('g', b.prog, 'in progress')}${cnt('r', b.ready, 'engine-ready')}${cnt('k', b.block, 'blocked')}${cnt('h', b.human, 'needs you')}</div>`
          : ''
      return (
        `<div class="ms"><div class="name${shut ? ' done' : ''}">${esc(short)}${shut ? ' &#10003;' : ''}${tag}</div>` +
        `<div class="bar">${seg('c', b.closed, 'closed, on main')}${seg('d', b.done, 'done, awaiting promotion')}` +
        `${seg('g', b.prog, 'in progress')}${seg('r', b.ready, 'engine-ready')}` +
        `${seg('k', b.block, 'blocked by another issue')}${seg('h', b.human, 'needs you')}</div>` +
        `<div class="num">${b.closed}${b.done > 0 ? `+${b.done}` : ''}/${total} &middot; ${Math.floor(pct(b.closed + b.done))}%</div>` +
        `${breakdown}</div>`
      )
    })
    .join('')
}

function epicCards(data: Sitrep): string {
  if (data.epics.length === 0) return '<div class="empty">No open epics.</div>'
  return data.epics
    .map((epic) => {
      const total = epic.sub_issues_summary?.total ?? 0
      const done = epic.sub_issues_summary?.completed ?? 0
      const pct = total > 0 ? Math.floor((100 * done) / total) : 0
      const title = epic.title.replace(/^Epic:\s*/, '')
      return (
        `<div class="card epic"><div class="t"><span class="n">#${epic.number}</span> ${esc(title)}</div>` +
        `<div class="rowb"><div class="bar" style="flex:1"><i style="width:${pct}%"></i></div>` +
        `<div class="num">${done}/${total}</div></div></div>`
      )
    })
    .join('')
}

type Column = 'ready' | 'prog' | 'test' | 'block' | 'done'

function boardBucket(issue: Issue): Column {
  const label = labelNames(issue)
  if (label.includes('status:in-progress')) return 'prog'
  if (label.includes('status:done')) return 'done'
  if (label.includes('blocked')) return 'block'
  if (
    label.includes('status:needs-human') ||
    label.includes('test:hardware') ||
    label.includes('test:manual') ||
    label.includes('test:ci')
  ) {
    return 'test'
  }
  return 'ready'
}

function board(data: Sitrep): string {
  const work = data.issues.filter((it) => !isEpic(it))
  const columns: [Column, string][] = [
    ['ready', 'Ready'],
    ['prog', 'In progress'],
    ['test', 'Needs testing'],
    ['block', 'Blocked'],
    ['done', 'Done, promoting'],
  ]
  return columns
    .map(([key, label]) => {
      const items = work.filter((it) => boardBucket(it) === key)
      const chips =
        items.length === 0
          ? '<div class="empty">empty</div>'
          : items
              .slice(0, 40)
              .map((it) => {
                const phase = /^Phase [0-9]+/.test(milestoneOf(it))
                  ? milestoneOf(it).split(':')[0]
                  : ''
                return (
                  `<div class="chip"><span class="id">#${it.number}</span>` +
                  `<div class="ti">${esc(it.title)}</div>` +
                  (phase ? `<div class="mtag">${esc(phase)}</div>` : '') +
                  '</div>'
                )
              })
              .join('')
      return `<div class="col ${key}"><h3>${label}<span class="c">${items.length}</span></h3>${chips}</div>`
    })
    .join('')
}

function pullRequests(data: Sitrep): string {
  if (data.prs.length === 0) return '<div class="empty">No open pull requests.</div>'
  const status = (pr: Sitrep['prs'][number]): string => {
    if (pr.isDraft || !pr.rollup) return 'd'
    if (['FAILURE', 'ERROR'].includes(pr.rollup)) return 'r'
    if (['PENDING', 'EXPECTED'].includes(pr.rollup)) return 'p'
    return 'g'
  }
  return [...data.prs]
    .sort((a, b) => (status(a) === 'r' ? 0 : 1) - (status(b) === 'r' ? 0 : 1))
    .map(
      (pr) =>
        `<div class="pr"><span class="st ${status(pr)}"></span><span class="id">#${pr.number}</span>` +
        `<span class="ti">${esc(pr.title)}</span>` +
        `<span class="rv">${pr.isDraft ? 'draft' : esc((pr.reviewDecision ?? 'no review').toLowerCase().replace(/_/g, ' '))}</span></div>`,
    )
    .join('')
}

function landed(data: Sitrep): string {
  if (data.merged.length === 0) return '<div class="empty">No recent merges.</div>'
  return data.merged
    .map((pr) => `<div class="mg"><span class="id">#${pr.number}</span> ${esc(pr.title)}</div>`)
    .join('')
}

export function renderSitrep(data: Sitrep, viewer: string): string {
  const paused = data.state.paused === true
  const floor = String(
    data.state.active_milestone ?? data.state.milestone_floor ?? data.state.floor ?? 'n/a',
  )
  const online = data.runners.filter((r) => r.status === 'online').length
  const red = data.prs.filter((pr) => ['FAILURE', 'ERROR'].includes(pr.rollup ?? '')).length
  const lastLanded = data.merged[0] ? relative(data.merged[0].mergedAt) : 'unknown'
  const openMilestones = data.milestones.filter((ms) => ms.state === 'open').length
  const runnerDots = data.runnersError
    ? `<span class="rn">runner list unavailable</span>`
    : data.runners
        .map((r) => {
          const cls = r.status === 'online' ? (r.busy ? 'busy' : 'on') : 'off'
          return `<span class="rn"><span class="led ${cls}"></span>${esc(r.name)}</span>`
        })
        .join('')
  const wave = [-0.9, -0.1, -0.7, -0.3, -0.5, -0.2, -0.8, -0.4, -0.6]
    .map((delay) => `<span style="animation-delay:${delay}s"></span>`)
    .join('')

  return `<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Sotto SITREP</title>
<meta name="robots" content="noindex,nofollow">
<style>${styles}</style></head><body><div class="wrap">
<header>
  <div class="wv">${wave}</div>
  <div><div class="mark">SOTTO<span class="dot">.</span></div><div class="sub">Situation Report</div></div>
  <div class="meta">v<b>${esc(data.version)}</b> &nbsp;&middot;&nbsp; generated <b>${data.generated.replace('T', ' ').slice(0, 19)} UTC</b><br><span>engine last landed ${lastLanded}</span></div>
</header>

<h2>Command deck</h2>
<div class="grid cards">
  <div class="card"><div class="k">Engine</div><div style="margin-top:8px">${paused ? '<span class="pill pause">&#9208; PAUSED</span>' : '<span class="pill run">&#9654; RUNNING</span>'}</div><div style="margin-top:10px;color:var(--mute);font-size:12px">Milestone floor: <b style="color:var(--ink)">${esc(floor)}</b><br>Last landed: <b style="color:var(--ink)">${lastLanded}</b></div></div>
  <div class="card"><div class="k">Self-hosted runners</div><div class="v">${online}/${data.runners.length}<span style="font-size:13px;color:var(--mute)"> online</span></div><div class="dotwrap">${runnerDots}</div></div>
  <div class="card"><div class="k">Open PRs</div><div class="v">${data.prs.length}</div><div style="margin-top:8px;font-size:12px;color:var(--mute)"><span style="color:var(--teal)">&#9679; ${data.prs.length - red} green</span> &nbsp; <span style="color:var(--coral)">&#9679; ${red} red</span></div></div>
  <div class="card"><div class="k">Open issues</div><div class="v">${data.issues.length}</div><div style="margin-top:8px;font-size:12px;color:var(--mute)">across ${openMilestones} active milestones</div></div>
</div>

<h2>Milestones</h2>
<div class="legend"><span><b class="c"></b> closed, on main</span><span><b class="d"></b> done, awaiting promotion</span><span><b class="g"></b> in progress</span><span><b class="r"></b> engine can pick up</span><span><b class="k"></b> blocked by another issue</span><span><b class="h"></b> needs you</span></div>
<div>${milestoneRows(data)}</div>
<h2>Epics</h2><div class="grid epics">${epicCards(data)}</div>
<h2>Open pull requests</h2><div>${pullRequests(data)}</div>
<h2>Recently landed</h2><div>${landed(data)}</div>
<h2>Issue board</h2><div class="grid board">${board(data)}</div>
<h2>Engine STATE.json</h2><details><summary>show raw state</summary><pre>${esc(JSON.stringify(data.state, null, 2))}</pre></details>

<div class="foot">Live from the GitHub API on every refresh &middot; signed in as ${esc(viewer)}</div>
</div></body></html>`
}

export function renderDenied(reason: string, configured: boolean): string {
  const help = configured
    ? 'Sign in through Cloudflare Access and try again.'
    : 'Set ACCESS_TEAM and ACCESS_AUD on this Worker, and put a Cloudflare Access application in front of it. Until then it serves nobody: this page renders a private repository.'
  return `<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Sotto SITREP</title>
<meta name="robots" content="noindex,nofollow">
<style>${styles}</style></head><body><div class="wrap">
<header><div><div class="mark">SOTTO<span class="dot">.</span></div><div class="sub">Situation Report</div></div></header>
<h2>Not authorized</h2>
<div class="card"><div class="k">Reason</div><div style="margin-top:6px">${esc(reason)}</div>
<div style="margin-top:14px;color:var(--mute);font-size:12px">${esc(help)}</div></div>
</div></body></html>`
}
