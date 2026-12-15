import type { RecoveryCriteria, VerificationRun } from '../lib/types'
import { pct, utc, utcDate } from '../lib/format'
import { VerificationChip } from './state'
import { Card } from './ui'
import { cx } from '../lib/cx'

export function Verification({ runs, rp }: { runs: VerificationRun[]; rp: RecoveryCriteria }) {
  const run = runs.at(-1)
  if (!run) return null
  const windows = run.windows ?? []
  return (
    <Card title="Verification" id="verification" actions={<VerificationChip outcome={run.outcome} />}>
      <div className="space-y-3">
        <p className="text-xs text-faint">
          Watching from {utc(run.observe_from, true)} UTC, deadline {utcDate(run.deadline_at)}
        </p>
        {windows.length === 0 ? (
          <p className="text-sm text-muted">
            Waiting for the first complete minute after the change; metrics arrive about {rp.ingestion_lag_min} minutes late.
          </p>
        ) : (
          <table className="w-full text-sm">
            <caption className="sr-only">One-minute windows after the rollback</caption>
            <thead className="text-xs text-faint">
              <tr>
                <th scope="col" className="pb-1 text-left font-normal">Minute (UTC)</th>
                <th scope="col" className="pb-1 text-right font-normal">Requests</th>
                <th scope="col" className="pb-1 text-right font-normal">5xx</th>
                <th scope="col" className="pb-1 text-right font-normal">Rate</th>
              </tr>
            </thead>
            <tbody>
              {windows.map((w) => {
                const bad = w.missing || (w.error_rate_pct ?? 0) >= rp.max_error_rate_pct
                return (
                  <tr key={w.start} className="border-t border-line tabular-nums">
                    <td className="py-1.5">{utc(w.start)}–{utc(w.end)}</td>
                    <td className="py-1.5 text-right text-muted">{w.missing ? '—' : w.requests}</td>
                    <td className="py-1.5 text-right text-muted">{w.missing ? '—' : w.errors}</td>
                    <td className={cx('py-1.5 text-right font-medium', bad ? 'text-bad' : 'text-ok')}>
                      {w.missing ? 'missing' : pct(w.error_rate_pct)}
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        )}
        {run.reasons && run.reasons.length > 0 && (
          <ul className="list-disc space-y-0.5 pl-5 text-sm text-muted">
            {run.reasons.map((r) => (
              <li key={r}>{r}</li>
            ))}
          </ul>
        )}
      </div>
    </Card>
  )
}
