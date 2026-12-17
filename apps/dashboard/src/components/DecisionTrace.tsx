import { CheckCircle2, Circle, CircleDot, MinusCircle, XCircle, type LucideIcon } from 'lucide-react'
import { span, utc } from '../lib/format'
import { GATES, type GateResult, type Stage, type StageStatus, type TraceFact, type TraceWindow } from '../lib/trace'
import { cx } from '../lib/cx'
import { Mono } from './ui'

const STATUS: Record<StageStatus, [LucideIcon, string, string]> = {
  done: [CheckCircle2, 'text-ok', 'Done'],
  failed: [XCircle, 'text-bad', 'Stopped here'],
  active: [CircleDot, 'text-info', 'In progress'],
  waiting: [Circle, 'text-faint', 'Not yet'],
  skipped: [MinusCircle, 'text-faint', 'Not reached'],
}

function StatusIcon({ status, className }: { status: StageStatus; className?: string }) {
  const [Icon, color] = STATUS[status]
  return <Icon className={cx('shrink-0', color, status === 'active' && 'animate-pulse', className)} aria-hidden />
}

function offset(openedAt: string, at: string | null): string | null {
  if (!at) return null
  return `+${span(new Date(at).getTime() - new Date(openedAt).getTime())}`
}

/** The whole pipeline in one row: where the incident is, and where it stopped. */
function Rail({ stages, openedAt }: { stages: Stage[]; openedAt: string }) {
  return (
    <ol aria-label="Pipeline stages" className="flex flex-wrap gap-y-1.5">
      {stages.map((s, n) => (
        <li key={s.id} className="flex min-w-0 shrink-0 items-center gap-1">
          <a
            href={`#trace-${s.id}`}
            className={cx(
              'flex items-center gap-1.5 rounded-md border px-2 py-1.5 text-xs hover:bg-raised',
              s.status === 'failed' ? 'border-bad/40 bg-bad-bg' : s.status === 'active' ? 'border-info/40 bg-info-bg' : 'border-line',
            )}
          >
            <StatusIcon status={s.status} className="size-3.5" />
            <span className={cx('font-medium', s.status === 'skipped' || s.status === 'waiting' ? 'text-muted' : 'text-fg')}>
              {s.title}
            </span>
            {offset(openedAt, s.at) && <span className="text-faint tabular-nums">{offset(openedAt, s.at)}</span>}
            <span className="sr-only">: {STATUS[s.status][2]}</span>
          </a>
          {n < stages.length - 1 && <span className="h-px w-2 bg-line-strong" aria-hidden />}
        </li>
      ))}
    </ol>
  )
}

function Facts({ facts, className }: { facts: TraceFact[]; className?: string }) {
  if (!facts.length) return null
  const withRequired = facts.some((f) => f.required)
  return (
    // Revision names are long and unbroken: fixed columns that wrap anywhere keep the table
    // inside a phone screen. There the threshold moves under the value.
    <table className={cx('mt-2 w-full table-fixed text-left text-xs [overflow-wrap:anywhere]', className)}>
      <thead className="sr-only">
        <tr>
          <th>Measure</th>
          <th>Observed</th>
          {withRequired && <th className="hidden sm:table-cell">Needed</th>}
        </tr>
      </thead>
      <tbody>
        {facts.map((f) => (
          <tr key={f.label} className="border-t border-line first:border-t-0">
            <th scope="row" className="w-1/3 py-1 pr-3 align-top font-normal text-muted sm:w-2/5">
              {f.label}
            </th>
            <td className="py-1 pr-3 align-top text-fg">
              {f.observed}
              {f.required && <span className="block text-faint sm:hidden"> need {f.required}</span>}
            </td>
            {withRequired && (
              <td className="hidden py-1 align-top text-faint sm:table-cell">{f.required ? `need ${f.required}` : ''}</td>
            )}
          </tr>
        ))}
      </tbody>
    </table>
  )
}

function Gates({ gates, unattributed }: { gates: GateResult[]; unattributed?: string[] }) {
  return (
    <div className="mt-3 space-y-2">
      <ul className="grid gap-2 xl:grid-cols-2">
        {gates.map((g) => {
          const [title, rule] = GATES[g.gate] ?? [g.gate, '']
          return (
            <li key={g.gate} className={cx('rounded-md border p-3', g.ok ? 'border-line' : 'border-bad/40 bg-bad-bg/40')}>
              <div className="flex items-start gap-2">
                <StatusIcon status={g.ok ? 'done' : 'failed'} className="mt-0.5 size-4" />
                <div className="min-w-0 flex-1">
                  <p className="text-sm font-medium">
                    {title} <span className="sr-only">{g.ok ? 'passed' : 'blocked'}</span>
                  </p>
                  <p className="text-xs text-muted">{rule}</p>
                  <Facts facts={g.facts} />
                  {g.problems.map((p) => (
                    <p key={p} className="mt-1.5 text-xs text-bad [overflow-wrap:anywhere]">
                      {p}
                    </p>
                  ))}
                </div>
                <span className={cx('shrink-0 text-xs font-medium', g.ok ? 'text-ok' : 'text-bad')} aria-hidden>
                  {g.ok ? 'Pass' : 'Block'}
                </span>
              </div>
            </li>
          )
        })}
      </ul>
      {unattributed && unattributed.length > 0 && (
        <div className="rounded-md border border-line p-3 text-xs">
          <p className="text-muted">
            This incident was decided before gates recorded their measurements. The policy&apos;s reasons, word for word:
          </p>
          <ul className="mt-1.5 list-disc space-y-1 pl-4 text-bad">
            {unattributed.map((r) => (
              <li key={r}>{r}</li>
            ))}
          </ul>
        </div>
      )}
    </div>
  )
}

/** Each verification window against the recovery bar: the value is printed, the bar only helps. */
function Windows({ windows, threshold }: { windows: TraceWindow[]; threshold: number }) {
  if (!windows.length) return null
  const scale = Math.max(threshold * 3, ...windows.map((w) => w.errorRatePct ?? 0))
  return (
    <ul className="mt-3 space-y-1.5" aria-label="Verification windows">
      {windows.map((w) => {
        const rate = w.errorRatePct
        const over = rate != null && rate >= threshold
        return (
          <li key={w.start} className="grid grid-cols-[3.5rem_minmax(0,1fr)_7.5rem] items-center gap-3 text-xs">
            <span className="text-muted tabular-nums">{utc(w.start)}</span>
            <span className="relative h-2 rounded-full bg-raised" aria-hidden>
              {rate != null && (
                <span
                  className={cx('absolute inset-y-0 left-0 rounded-full', over ? 'bg-bad' : 'bg-ok')}
                  style={{ width: `${Math.max(2, (rate / scale) * 100)}%` }}
                />
              )}
              <span className="absolute -inset-y-1 w-px bg-warn" style={{ left: `${(threshold / scale) * 100}%` }} />
            </span>
            <span className={cx('tabular-nums', over ? 'text-bad' : 'text-fg')}>
              {w.missing || rate == null ? 'no data' : `${rate.toFixed(2)}%`}
              <span className="text-faint"> of {w.requests}</span>
            </span>
          </li>
        )
      })}
      <li className="pl-[4.25rem] text-xs text-faint">Amber line: the {threshold}% recovery bar</li>
    </ul>
  )
}

export function DecisionTrace({ stages, openedAt, attempt }: { stages: Stage[]; openedAt: string; attempt: number }) {
  const stopped = stages.find((s) => s.status === 'failed')
  const current = stages.find((s) => s.status === 'active')
  return (
    <div className="space-y-4">
      <div className="space-y-2">
        <p className="text-sm text-muted">
          {stopped
            ? `Stopped at ${stopped.title.toLowerCase()}: ${stopped.summary}.`
            : current
              ? `Now at ${current.title.toLowerCase()}: ${current.summary}.`
              : stages.at(-1)?.status === 'done'
                ? 'Every stage completed.'
                : 'Waiting for the next stage.'}
          {attempt > 1 && ` Showing attempt ${attempt}; earlier attempts are in the timeline.`}
        </p>
        <Rail stages={stages} openedAt={openedAt} />
      </div>

      <ol className="relative">
        {stages.map((s, n) => (
          <li key={s.id} id={`trace-${s.id}`} className="relative flex scroll-mt-20 gap-3 pb-5 last:pb-0">
            {n < stages.length - 1 && <span className="absolute top-6 bottom-0 left-[9px] w-px bg-line" aria-hidden />}
            <StatusIcon status={s.status} className="relative mt-0.5 size-5 bg-surface" />
            <div className={cx('min-w-0 flex-1', (s.status === 'skipped' || s.status === 'waiting') && 'opacity-75')}>
              <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
                <h3 className="text-sm font-semibold">{s.title}</h3>
                <span className={cx('text-xs', STATUS[s.status][1])}>{STATUS[s.status][2]}</span>
                {s.at && (
                  <span className="text-xs text-faint tabular-nums">
                    {offset(openedAt, s.at)} · {utc(s.at, true)} UTC
                  </span>
                )}
              </div>
              <p className="mt-0.5 text-sm break-words">{s.id === 'proposal' && s.status === 'done' ? <Mono>{s.summary}</Mono> : s.summary}</p>
              <Facts facts={s.facts} className="max-w-2xl" />
              {s.gates && <Gates gates={s.gates} unattributed={s.unattributed} />}
              {s.windows && s.thresholdPct != null && <Windows windows={s.windows} threshold={s.thresholdPct} />}
              {s.notes?.map((note) => (
                <p key={note} className="mt-1.5 text-xs text-muted">
                  {note}
                </p>
              ))}
            </div>
          </li>
        ))}
      </ol>
    </div>
  )
}
