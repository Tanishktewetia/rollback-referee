import { X } from 'lucide-react'
import { useEffect, useRef, useState, type ReactNode } from 'react'
import type { EvidenceRow } from '../lib/types'
import { humanize, utc } from '../lib/format'
import { EvidenceContext, describeEvidence, useEvidence } from '../lib/evidence'
import { ErrorRateChart } from './ErrorRateChart'
import { Badge, Button, Mono } from './ui'
import { cx } from '../lib/cx'

export function EvidenceProvider({ rows, children }: { rows: EvidenceRow[]; children: ReactNode }) {
  const [openId, setOpenId] = useState<string | null>(null)
  const map = new Map(rows.map((r) => [r.id, r]))
  return (
    <EvidenceContext value={{ rows: map, open: setOpenId }}>
      {children}
      <EvidenceDialog row={openId ? (map.get(openId) ?? null) : null} id={openId} onClose={() => setOpenId(null)} />
    </EvidenceContext>
  )
}

const kindTone: Record<string, 'bad' | 'warn' | 'info' | 'neutral'> = {
  telemetry_gap: 'warn',
  error_group: 'bad',
}

export function EvidenceChip({ id, tone }: { id: string; tone?: 'ok' | 'bad' }) {
  const { rows, open } = useEvidence()
  const row = rows.get(id)
  return (
    <button
      type="button"
      onClick={() => open(id)}
      className={cx(
        'group flex w-full min-h-10 cursor-pointer flex-col items-start gap-0.5 rounded-md border px-2.5 py-1.5 text-left transition-colors',
        tone === 'ok' && 'border-ok/25 hover:border-ok/60',
        tone === 'bad' && 'border-bad/25 hover:border-bad/60',
        !tone && 'border-line-strong hover:border-muted',
      )}
      aria-label={`Open evidence ${id}`}
    >
      <Mono className="text-xs text-muted group-hover:text-fg">{id}</Mono>
      {row && <span className="text-xs text-fg">{describeEvidence(row)}</span>}
      {!row && <span className="text-xs text-warn">not in the evidence set</span>}
    </button>
  )
}

function EvidenceDialog({
  row,
  id,
  onClose,
}: {
  row: EvidenceRow | null
  id: string | null
  onClose: () => void
}) {
  const ref = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const d = ref.current
    if (!d) return
    if (id && !d.open) d.showModal()
    if (!id && d.open) d.close()
  }, [id])
  const obs = row?.observations as Record<string, unknown> | undefined
  const points = obs?.points_minute_requests_errors as [number, number, number][] | undefined
  return (
    <dialog
      ref={ref}
      onClose={onClose}
      onClick={(e) => e.target === ref.current && onClose()}
      aria-labelledby="evidence-title"
      className="m-auto w-[min(44rem,calc(100vw-2rem))] rounded-lg border border-line-strong bg-surface p-0 text-fg backdrop:bg-black/70"
    >
      {id && (
        <div className="max-h-[85vh] overflow-y-auto">
          <header className="sticky top-0 flex items-start justify-between gap-3 border-b border-line bg-surface px-5 py-3">
            <div>
              <h2 id="evidence-title" className="font-mono text-sm font-semibold">{id}</h2>
              {row && (
                <div className="mt-1 flex flex-wrap items-center gap-2 text-xs text-muted">
                  <Badge tone={kindTone[row.kind] ?? 'neutral'}>{humanize(row.kind)}</Badge>
                  {row.revision && <Mono>{row.revision}</Mono>}
                  {row.window_start && (
                    <span>
                      {utc(row.window_start)}–{utc(row.window_end)} UTC
                    </span>
                  )}
                </div>
              )}
            </div>
            <Button variant="ghost" onClick={onClose} aria-label="Close evidence">
              <X className="size-4" aria-hidden />
            </Button>
          </header>
          <div className="space-y-4 p-5">
            {!row && <p className="text-sm text-warn">This ID isn't in the investigation's evidence set.</p>}
            {row && (
              <>
                <p className="text-sm">{describeEvidence(row)}</p>
                {points && points.length > 0 && (
                  <ErrorRateChart
                    series={[{ label: row.revision ?? 'revision', points }]}
                    title="5xx rate per minute (minutes relative to the alert)"
                  />
                )}
                <div>
                  <h3 className="mb-1.5 text-xs font-medium text-faint">Raw row, exactly as the model saw it</h3>
                  <pre className="max-h-96 overflow-auto rounded-md border border-line bg-canvas p-3 font-mono text-xs leading-relaxed text-muted">
                    {JSON.stringify(row.observations, null, 2)}
                  </pre>
                </div>
                {row.sha256 && (
                  <p className="text-xs text-faint">
                    sha256 <Mono className="break-all">{row.sha256}</Mono>
                  </p>
                )}
              </>
            )}
          </div>
        </div>
      )}
    </dialog>
  )
}
