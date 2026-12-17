import { useState } from 'react'
import { cx } from '../lib/cx'
import type { DayOutcomes } from '../lib/types'

// Stacked from the baseline: resolved, still active, escalated. Green and red never touch,
// which keeps the pair apart for red-green colour blindness (checked with the dataviz
// palette validator in both themes). Labels, the tooltip and the table carry the meaning
// too, so colour is never the only cue.
const SERIES = [
  { key: 'resolved', label: 'Resolved', color: 'var(--color-ok)' },
  { key: 'active', label: 'Still active', color: 'var(--color-chart-1)' },
  { key: 'escalated', label: 'Escalated', color: 'var(--color-bad)' },
] as const

const total = (d: DayOutcomes) => d.resolved + d.active + d.escalated

/** "Dec 4" from "2026-12-04", read as a UTC calendar day. */
function dayLabel(day: string): string {
  return new Date(`${day}T00:00:00Z`).toLocaleDateString('en-US', {
    month: 'short',
    day: 'numeric',
    timeZone: 'UTC',
  })
}

export function OutcomeChart({ days }: { days: DayOutcomes[] }) {
  const [hover, setHover] = useState<number | null>(null)
  const peak = Math.max(0, ...days.map(total))
  const top = Math.max(2, peak + (peak % 2)) // even, so the middle gridline is a whole number
  const ticks = [top, top / 2, 0]
  const shown = hover === null ? null : days[hover]

  return (
    <figure className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <figcaption className="text-xs text-faint">
          Incidents opened per UTC day, by where they ended up
        </figcaption>
        <ul className="flex flex-wrap gap-3 text-xs text-muted" aria-label="Legend">
          {SERIES.map((s) => (
            <li key={s.key} className="flex items-center gap-1.5">
              <span className="size-2.5 rounded-sm" style={{ background: s.color }} aria-hidden />
              {s.label}
            </li>
          ))}
        </ul>
      </div>

      <div className="flex gap-2">
        <div className="flex h-44 flex-col justify-between text-right text-[0.6875rem] tabular-nums text-faint" aria-hidden>
          {ticks.map((t) => (
            <span key={t} className="-my-1.5 leading-3">
              {t}
            </span>
          ))}
        </div>
        <div className="relative min-w-0 flex-1">
          <div className="pointer-events-none absolute inset-x-0 top-0 flex h-44 flex-col justify-between" aria-hidden>
            {ticks.map((t) => (
              <div key={t} className={cx('border-t', t === 0 ? 'border-line-strong' : 'border-line/70 border-dashed')} />
            ))}
          </div>
          <ol className="relative flex h-44 items-end gap-1 sm:gap-1.5" aria-label="Incidents per day">
            {days.map((d, i) => {
              const n = total(d)
              const parts = SERIES.filter((s) => d[s.key] > 0)
              return (
                <li
                  key={d.day}
                  tabIndex={0}
                  onMouseEnter={() => setHover(i)}
                  onMouseLeave={() => setHover(null)}
                  onFocus={() => setHover(i)}
                  onBlur={() => setHover(null)}
                  aria-label={`${dayLabel(d.day)}: ${n} opened, ${d.resolved} resolved, ${d.active} still active, ${d.escalated} escalated`}
                  className={cx(
                    'flex h-full flex-1 cursor-default flex-col-reverse rounded-t-[4px] outline-offset-2',
                    hover === i && 'bg-raised/60',
                  )}
                >
                  <div className="flex flex-col-reverse gap-0.5" style={{ height: `${(n / top) * 100}%` }}>
                    {parts.map((s, j) => (
                      <div
                        key={s.key}
                        className={cx('min-h-0.5', j === parts.length - 1 && 'rounded-t-[4px]')}
                        style={{ background: s.color, flexGrow: d[s.key], flexBasis: 0 }}
                      />
                    ))}
                  </div>
                </li>
              )
            })}
          </ol>
          {shown && hover !== null && (
            <div
              role="status"
              className="pointer-events-none absolute top-1 z-10 w-40 rounded-md border border-line bg-surface p-2.5 text-xs shadow-(--shadow-pop)"
              style={{
                // Beside the bar, inside the plot, so it covers neither the bar nor the legend.
                left: `${((hover >= days.length / 2 ? hover : hover + 1) / days.length) * 100}%`,
                transform: `translateX(${hover >= days.length / 2 ? 'calc(-100% - 8px)' : '8px'})`,
              }}
            >
              <div className="mb-1.5 font-medium text-fg">
                {dayLabel(shown.day)} · {total(shown)} opened
              </div>
              {SERIES.map((s) => (
                <div key={s.key} className="flex items-center justify-between gap-3 text-muted">
                  <span className="flex items-center gap-1.5">
                    <span className="size-2 rounded-sm" style={{ background: s.color }} aria-hidden />
                    {s.label}
                  </span>
                  <span className="tabular-nums text-fg">{shown[s.key]}</span>
                </div>
              ))}
            </div>
          )}
          <div className="mt-1.5 flex gap-1 text-[0.6875rem] text-faint sm:gap-1.5" aria-hidden>
            {days.map((d, i) => {
              const last = days.length - 1
              // Every other day on wide screens; first, middle and last on phones.
              const wide = i % 2 === last % 2
              const narrow = i === 0 || i === last || i === Math.floor(last / 2)
              return (
                <span key={d.day} className="flex min-w-0 flex-1 justify-center whitespace-nowrap">
                  <span className={cx(!narrow && 'hidden', wide && 'sm:inline', !wide && 'sm:hidden')}>
                    {dayLabel(d.day)}
                  </span>
                </span>
              )
            })}
          </div>
        </div>
      </div>

      <details className="text-sm">
        <summary className="cursor-pointer text-xs text-muted hover:text-fg">Show as table</summary>
        <table className="mt-2 w-full text-left text-xs">
          <caption className="sr-only">Incidents opened per UTC day, by outcome</caption>
          <thead className="text-faint">
            <tr>
              <th scope="col" className="py-1 font-medium">Day (UTC)</th>
              <th scope="col" className="py-1 text-right font-medium">Opened</th>
              {SERIES.map((s) => (
                <th key={s.key} scope="col" className="py-1 text-right font-medium">
                  {s.label}
                </th>
              ))}
            </tr>
          </thead>
          <tbody className="divide-y divide-line tabular-nums">
            {days.map((d) => (
              <tr key={d.day}>
                <th scope="row" className="py-1 font-normal text-muted">{d.day}</th>
                <td className="py-1 text-right">{total(d)}</td>
                {SERIES.map((s) => (
                  <td key={s.key} className="py-1 text-right">{d[s.key]}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </details>
    </figure>
  )
}
