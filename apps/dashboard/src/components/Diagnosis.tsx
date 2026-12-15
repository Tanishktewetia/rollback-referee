import { useState } from 'react'
import type { EvidenceRow, Investigation } from '../lib/types'
import { humanize, usd } from '../lib/format'
import { describeEvidence, useEvidence } from '../lib/evidence'
import { EvidenceChip } from './evidence'
import { Badge, Card, Empty, Mono, type Tone } from './ui'
import { cx } from '../lib/cx'

const outcomeText: Record<string, [Tone, string]> = {
  likely_cause: ['info', 'Likely cause found'],
  insufficient_evidence: ['warn', 'Insufficient evidence'],
  no_incident: ['neutral', 'No incident'],
}

const sourceText: Record<string, string> = {
  model: 'model report, validated',
  model_repaired: 'model report, repaired once',
  fallback: 'deterministic fallback (model output failed validation)',
}

const confidenceTone: Record<string, Tone> = { high: 'ok', medium: 'info', low: 'neutral' }

export function Diagnosis({ inv, gaps }: { inv: Investigation | null; gaps: EvidenceRow[] }) {
  const [selected, setSelected] = useState(0)
  if (!inv) {
    return (
      <Card title="Diagnosis" id="diagnosis">
        <Empty>No investigation yet.</Empty>
      </Card>
    )
  }
  const report = inv.report
  if (!report) {
    return (
      <Card title="Diagnosis" id="diagnosis">
        <Empty>Investigation {inv.status.toLowerCase()}…</Empty>
      </Card>
    )
  }
  const hyps = report.hypotheses ?? []
  const h = hyps.length ? hyps[Math.min(selected, hyps.length - 1)] : null
  const [tone, label] = outcomeText[report.outcome] ?? ['neutral', report.outcome]

  return (
    <Card
      id="diagnosis"
      title="Diagnosis"
      actions={
        <div className="flex items-center gap-2">
          <Badge tone={tone}>{label}</Badge>
          {inv.report_source && (
            <Badge tone={inv.report_source === 'fallback' ? 'warn' : 'neutral'} title={sourceText[inv.report_source]}>
              {inv.report_source.replace('_', ' ')}
            </Badge>
          )}
        </div>
      }
    >
      <div className="space-y-4">
        {report.suspect_revision && (
          <p className="text-sm text-muted">
            Suspect revision <Mono className="text-fg">{report.suspect_revision}</Mono>
          </p>
        )}

        {hyps.length > 1 && (
          <div role="tablist" aria-label="Hypotheses" className="flex flex-wrap gap-1.5">
            {hyps.map((x, i) => (
              <button
                key={i}
                role="tab"
                id={`hyp-tab-${i}`}
                aria-selected={i === selected}
                aria-controls="hyp-panel"
                onClick={() => setSelected(i)}
                className={cx(
                  'flex min-h-9 cursor-pointer items-center gap-2 rounded-md px-3 text-sm ring-1 ring-inset transition-colors',
                  i === selected ? 'bg-raised text-fg ring-line-strong' : 'text-muted ring-line hover:text-fg',
                )}
              >
                <span className="text-xs text-faint">{i === 0 ? 'Leading' : `#${i + 1}`}</span>
                {humanize(x.cause)}
              </button>
            ))}
          </div>
        )}

        {!h && <p className="text-sm text-muted">The report has no hypotheses.</p>}
        {h && (
        <div id="hyp-panel" role={hyps.length > 1 ? 'tabpanel' : undefined} aria-labelledby={hyps.length > 1 ? `hyp-tab-${selected}` : undefined}>
          <div className="mb-3 flex flex-wrap items-center gap-2">
            <h3 className="font-medium">{humanize(h.cause)}</h3>
            <Badge tone={confidenceTone[h.confidence]}>{h.confidence} confidence</Badge>
          </div>
          <p className="mb-4 text-sm leading-relaxed text-fg">{h.statement}</p>

          <div className="@container">
          <div className="grid gap-4 @2xl:grid-cols-3">
            <Column title="Supports" count={h.supporting_evidence_ids.length} tone="ok">
              {h.supporting_evidence_ids.map((id) => <EvidenceChip key={id} id={id} tone="ok" />)}
            </Column>
            <Column title="Contradicts" count={h.contradicting_evidence_ids.length} tone="bad">
              {h.contradicting_evidence_ids.map((id) => <EvidenceChip key={id} id={id} tone="bad" />)}
            </Column>
            <Column title="Missing" count={report.missing_information.length + gaps.length} tone="warn">
              {gaps.map((g) => <MissingGap key={g.id} row={g} />)}
              {report.missing_information.map((m, i) => (
                <p key={i} className="rounded-md border border-warn/25 px-2.5 py-1.5 text-xs text-fg">
                  {m}
                </p>
              ))}
            </Column>
          </div>
          </div>
        </div>
        )}

        <div className="rounded-md border border-line bg-canvas px-3 py-2 text-sm">
          <span className="text-faint">Recommended next step: </span>
          {report.recommended_next_step}
        </div>

        <dl className="flex flex-wrap gap-x-6 gap-y-1 border-t border-line pt-3 text-xs text-faint">
          <div><dt className="inline">Model </dt><dd className="inline font-mono text-muted">{inv.model_id ?? '—'}</dd></div>
          <div><dt className="inline">Prompt </dt><dd className="inline font-mono text-muted">{inv.prompt_version ?? '—'}</dd></div>
          <div><dt className="inline">Tool calls </dt><dd className="inline text-muted">{inv.tool_calls}</dd></div>
          <div><dt className="inline">Tokens </dt><dd className="inline text-muted">{inv.input_tokens} in / {inv.output_tokens} out</dd></div>
          <div><dt className="inline">Cost </dt><dd className="inline text-muted">{usd(inv.cost_usd)}</dd></div>
          {inv.latency_ms !== null && inv.latency_ms > 0 && (
            <div><dt className="inline">Latency </dt><dd className="inline text-muted">{(inv.latency_ms / 1000).toFixed(1)}s</dd></div>
          )}
          <div>
            <dt className="inline">Unsupported claims caught </dt>
            <dd className="inline text-muted">{inv.unsupported_claims_before_validation}</dd>
          </div>
        </dl>
      </div>
    </Card>
  )
}

function Column({
  title,
  count,
  tone,
  children,
}: {
  title: string
  count: number
  tone: 'ok' | 'bad' | 'warn'
  children: React.ReactNode
}) {
  const color = { ok: 'text-ok', bad: 'text-bad', warn: 'text-warn' }[tone]
  return (
    <section aria-label={`${title} (${count})`} className="min-w-0">
      <h4 className={cx('mb-2 flex items-center gap-2 text-xs font-semibold uppercase tracking-wide', color)}>
        {title}
        <span className="rounded bg-raised px-1.5 text-faint">{count}</span>
      </h4>
      <div className="space-y-1.5">{count === 0 ? <p className="text-xs text-faint">None</p> : children}</div>
    </section>
  )
}

function MissingGap({ row }: { row: EvidenceRow }) {
  const { open } = useEvidence()
  return (
    <button
      type="button"
      onClick={() => open(row.id)}
      className="flex w-full min-h-10 cursor-pointer flex-col items-start gap-0.5 rounded-md border border-warn/25 px-2.5 py-1.5 text-left hover:border-warn/60"
      aria-label={`Open evidence ${row.id}`}
    >
      <Mono className="text-xs text-muted">{row.id}</Mono>
      <span className="text-xs text-fg">{describeEvidence(row)}</span>
    </button>
  )
}
