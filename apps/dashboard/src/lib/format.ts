import type { IncidentSummary } from './types'

// Formatting helpers. Every time is shown in UTC with its relative age, because incident
// timelines get compared against Cloud Monitoring, which speaks UTC.

export function utc(iso: string | null | undefined, withSeconds = false): string {
  if (!iso) return '—'
  const d = new Date(iso)
  const hh = String(d.getUTCHours()).padStart(2, '0')
  const mm = String(d.getUTCMinutes()).padStart(2, '0')
  const ss = String(d.getUTCSeconds()).padStart(2, '0')
  return withSeconds ? `${hh}:${mm}:${ss}` : `${hh}:${mm}`
}

export function utcDate(iso: string | null | undefined): string {
  if (!iso) return '—'
  const d = new Date(iso)
  return `${d.toISOString().slice(0, 10)} ${utc(iso)} UTC`
}

export function ago(iso: string | null | undefined, now: number = Date.now()): string {
  if (!iso) return '—'
  const s = Math.round((now - new Date(iso).getTime()) / 1000)
  if (s < 0) return 'just now'
  if (s < 60) return `${s}s ago`
  const m = Math.floor(s / 60)
  if (m < 60) return `${m}m ago`
  const h = Math.floor(m / 60)
  if (h < 48) return `${h}h ${m % 60}m ago`
  return `${Math.floor(h / 24)}d ago`
}

/** "9:41" style countdown; negative input means the deadline has passed. */
export function countdown(ms: number): string {
  if (ms <= 0) return '0:00'
  const total = Math.ceil(ms / 1000)
  const m = Math.floor(total / 60)
  const s = total % 60
  return `${m}:${String(s).padStart(2, '0')}`
}

export function pct(value: number | null | undefined, digits = 2): string {
  if (value === null || value === undefined) return 'n/a'
  return `${value.toFixed(digits)}%`
}

export function humanize(snake: string): string {
  const s = snake.replaceAll('_', ' ')
  return s.charAt(0).toUpperCase() + s.slice(1)
}

export function usd(value: number | null | undefined): string {
  if (value === null || value === undefined) return 'not priced'
  if (value === 0) return '$0'
  return value < 0.01 ? `$${value.toFixed(4)}` : `$${value.toFixed(2)}`
}

/** "42s", "14m", "3h 05m", "2d 4h": how long something took or has been running. */
export function span(ms: number): string {
  const s = Math.max(0, Math.round(ms / 1000))
  if (s < 60) return `${s}s`
  const m = Math.floor(s / 60)
  if (m < 60) return `${m}m`
  const h = Math.floor(m / 60)
  if (h < 48) return `${h}h ${String(m % 60).padStart(2, '0')}m`
  return `${Math.floor(h / 24)}d ${h % 24}h`
}

/** How long an incident took, or has been running so far, with the moment it ended. */
export function incidentDuration(
  i: Pick<IncidentSummary, 'opened_at' | 'updated_at' | 'resolved_at' | 'active'>,
  now: number,
): { text: string; title: string } {
  const opened = new Date(i.opened_at).getTime()
  if (i.resolved_at) {
    return { text: `resolved in ${span(new Date(i.resolved_at).getTime() - opened)}`, title: utcDate(i.resolved_at) }
  }
  if (i.active) return { text: `open ${span(now - opened)}`, title: 'still active' }
  return { text: `closed after ${span(new Date(i.updated_at).getTime() - opened)}`, title: utcDate(i.updated_at) }
}
