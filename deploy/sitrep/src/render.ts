// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

// The dashboard itself. Same markup and Sotto styling as the local generator in
// .claude/sitrep/sitrep.sh, rendered per request from live data.

import { styles } from './styles'
import { isEpic, labelNames, milestoneOf, type Breakdown, type Issue, type Sitrep } from './github'

// The Sotto logo, from brand/sotto-mark.svg (the mark) and brand/sotto-icon.svg (the
// squircle app icon). Inlined and self-contained so the page needs no extra request:
// `mark` is the header lockup glyph, `favicon` the base64 tab icon.
const mark = `<svg class="logo" viewBox="442 199 396 372" aria-hidden="true"><path fill="#E8DDCA" d="M777.28,490.12c31.3-30.68,48.46-70.21,48.46-111.99c0-91.65-83.32-166.21-185.74-166.21 c-102.42,0-185.74,74.56-185.74,166.21c0,91.65,83.32,166.21,185.74,166.21c22.27,0,43.99-3.48,64.65-10.34l65.22,23.27 c1.52,0.54,3.1,0.81,4.66,0.81c3.32,0,6.59-1.19,9.16-3.44c3.79-3.31,5.49-8.43,4.45-13.35L777.28,490.12z M757.78,478.22 l-4.66,4.25l10.43,49.14l-58.81-20.99l-3.69,1.31c-9.33,3.31-18.92,5.82-28.71,7.55c0.24-6.41,0.76-17.22,1.73-26.12 c1.49-13.6-1.49-25.4-7.86-28.35c-6.38-2.95-13.31,4.3-13.31,4.3s0.24-18.97-7.65-22.48c-7.89-3.51-15.94,6.54-15.94,6.54 c1.2-9.33-0.72-16.74-9.48-19.77c-8.77-3.03-17.85,14.27-17.85,14.27s0.32-62.97,0-77.47c-0.32-14.51-14.98-11-17.69-7.65 c-2.71,3.35-7.49,88.95-8.13,98.52c-0.06,0.96-0.32,2.04-0.73,3.22c-6.61,19.1-33.23,20.27-42.25,2.18 c-4.3-8.62-5.25-15.74-5.25-19.91c0-8.05,3.91-7.81,15.14-8.61c11.24-0.8,16.18-3.51,19.61-10.84s-1.91-15.14-0.4-23.27 c1.51-8.13,9.01-11,8.69-14.67c-0.21-2.47-6.16-4.6-10.01-5.73c-0.98-0.29-1.06-1.64-0.12-2.04c2.1-0.88,5.19-2.32,9.09-4.51 c6.5-3.65,3.59-11.24,0.64-16.42c-2.95-5.18-2.87-9.09-2.87-9.09c1.12-7.01,20.72-4.78,22.96-21.68 c2.23-16.9-29.75-46.84-29.33-60.9c0.52-17.49,18.59-24.89,21.13-25.84c17.92-5.95,37.32-9.21,57.57-9.21 c90.26,0,163.69,64.67,163.69,144.17C803.69,415.66,787.39,451.2,757.78,478.22z"/><circle cx="641.12" cy="374.97" r="16.34" fill="#FFB454"/><circle cx="690.29" cy="374.97" r="16.34" fill="#FFB454"/><circle cx="739.45" cy="374.97" r="16.34" fill="#FFB454"/></svg>`
const favicon = 'data:image/svg+xml;base64,PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCAxMDI0IDEwMjQiIGZpbGw9Im5vbmUiPgo8dGl0bGU+U290dG88L3RpdGxlPgo8cmVjdCB3aWR0aD0iMTAyNCIgaGVpZ2h0PSIxMDI0IiByeD0iMjI5IiByeT0iMjI5IiBmaWxsPSIjMEIwRDEwIi8+CjxnIHRyYW5zZm9ybT0idHJhbnNsYXRlKC04OTcuMzc2IC0zMzUuMjc3KSBzY2FsZSgyLjIwMjE1KSI+CjxnPgoJPHBhdGggZmlsbD0iI0U4RERDQSIgZD0iTTc3Ny4yOCw0OTAuMTJjMzEuMy0zMC42OCw0OC40Ni03MC4yMSw0OC40Ni0xMTEuOTljMC05MS42NS04My4zMi0xNjYuMjEtMTg1Ljc0LTE2Ni4yMQoJCWMtMTAyLjQyLDAtMTg1Ljc0LDc0LjU2LTE4NS43NCwxNjYuMjFjMCw5MS42NSw4My4zMiwxNjYuMjEsMTg1Ljc0LDE2Ni4yMWMyMi4yNywwLDQzLjk5LTMuNDgsNjQuNjUtMTAuMzRsNjUuMjIsMjMuMjcKCQljMS41MiwwLjU0LDMuMSwwLjgxLDQuNjYsMC44MWMzLjMyLDAsNi41OS0xLjE5LDkuMTYtMy40NGMzLjc5LTMuMzEsNS40OS04LjQzLDQuNDUtMTMuMzVMNzc3LjI4LDQ5MC4xMnogTTc1Ny43OCw0NzguMjIKCQlsLTQuNjYsNC4yNWwxMC40Myw0OS4xNGwtNTguODEtMjAuOTlsLTMuNjksMS4zMWMtOS4zMywzLjMxLTE4LjkyLDUuODItMjguNzEsNy41NWMwLjI0LTYuNDEsMC43Ni0xNy4yMiwxLjczLTI2LjEyCgkJYzEuNDktMTMuNi0xLjQ5LTI1LjQtNy44Ni0yOC4zNWMtNi4zOC0yLjk1LTEzLjMxLDQuMy0xMy4zMSw0LjNzMC4yNC0xOC45Ny03LjY1LTIyLjQ4Yy03Ljg5LTMuNTEtMTUuOTQsNi41NC0xNS45NCw2LjU0CgkJYzEuMi05LjMzLTAuNzItMTYuNzQtOS40OC0xOS43N2MtOC43Ny0zLjAzLTE3Ljg1LDE0LjI3LTE3Ljg1LDE0LjI3czAuMzItNjIuOTcsMC03Ny40N2MtMC4zMi0xNC41MS0xNC45OC0xMS0xNy42OS03LjY1CgkJYy0yLjcxLDMuMzUtNy40OSw4OC45NS04LjEzLDk4LjUyYy0wLjA2LDAuOTYtMC4zMiwyLjA0LTAuNzMsMy4yMmMtNi42MSwxOS4xLTMzLjIzLDIwLjI3LTQyLjI1LDIuMTgKCQljLTQuMy04LjYyLTUuMjUtMTUuNzQtNS4yNS0xOS45MWMwLTguMDUsMy45MS03LjgxLDE1LjE0LTguNjFjMTEuMjQtMC44LDE2LjE4LTMuNTEsMTkuNjEtMTAuODRzLTEuOTEtMTUuMTQtMC40LTIzLjI3CgkJYzEuNTEtOC4xMyw5LjAxLTExLDguNjktMTQuNjdjLTAuMjEtMi40Ny02LjE2LTQuNi0xMC4wMS01LjczYy0wLjk4LTAuMjktMS4wNi0xLjY0LTAuMTItMi4wNGMyLjEtMC44OCw1LjE5LTIuMzIsOS4wOS00LjUxCgkJYzYuNS0zLjY1LDMuNTktMTEuMjQsMC42NC0xNi40MmMtMi45NS01LjE4LTIuODctOS4wOS0yLjg3LTkuMDljMS4xMi03LjAxLDIwLjcyLTQuNzgsMjIuOTYtMjEuNjgKCQljMi4yMy0xNi45LTI5Ljc1LTQ2Ljg0LTI5LjMzLTYwLjljMC41Mi0xNy40OSwxOC41OS0yNC44OSwyMS4xMy0yNS44NGMxNy45Mi01Ljk1LDM3LjMyLTkuMjEsNTcuNTctOS4yMQoJCWM5MC4yNiwwLDE2My42OSw2NC42NywxNjMuNjksMTQ0LjE3QzgwMy42OSw0MTUuNjYsNzg3LjM5LDQ1MS4yLDc1Ny43OCw0NzguMjJ6Ii8+Cgk8Zz4KCQk8Y2lyY2xlIGZpbGw9IiNGRkI0NTQiIGN4PSI2NDEuMTIiIGN5PSIzNzQuOTciIHI9IjE2LjM0Ii8+Cgk8L2c+Cgk8Zz4KCQk8Y2lyY2xlIGZpbGw9IiNGRkI0NTQiIGN4PSI2OTAuMjkiIGN5PSIzNzQuOTciIHI9IjE2LjM0Ii8+Cgk8L2c+Cgk8Zz4KCQk8Y2lyY2xlIGZpbGw9IiNGRkI0NTQiIGN4PSI3MzkuNDUiIGN5PSIzNzQuOTciIHI9IjE2LjM0Ii8+Cgk8L2c+CjwvZz4KCjwvZz4KPC9zdmc+Cg=='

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
        `<span class="rv">${pr.isDraft ? 'draft' : esc((pr.reviewDecision ?? '').toLowerCase().replace(/_/g, ' '))}</span></div>`,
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

  return `<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Sotto SITREP</title>
<link rel="icon" href="${favicon}">
<meta name="robots" content="noindex,nofollow">
<style>${styles}</style></head><body><div class="wrap">
<header>
  ${mark}
  <div><div class="mark">SOTTO</div><div class="sub">Situation Report</div></div>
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
<link rel="icon" href="${favicon}">
<meta name="robots" content="noindex,nofollow">
<style>${styles}</style></head><body><div class="wrap">
<header>${mark}<div><div class="mark">SOTTO</div><div class="sub">Situation Report</div></div></header>
<h2>Not authorized</h2>
<div class="card"><div class="k">Reason</div><div style="margin-top:6px">${esc(reason)}</div>
<div style="margin-top:14px;color:var(--mute);font-size:12px">${esc(help)}</div></div>
</div></body></html>`
}
