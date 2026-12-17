import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Ban, Check, Clock, ShieldAlert } from 'lucide-react'
import { useState } from 'react'
import { ApiError, api } from '../lib/api'
import { useAuth } from '../lib/session'
import { countdown, humanize, utc, utcDate } from '../lib/format'
import { useNow } from '../lib/hooks'
import type { Action, EvidenceRow, IncidentDetail, ProbeResult, TrafficEntry } from '../lib/types'
import { ActionStateChip } from './state'
import { Badge, Button, Card, ErrorNote, Mono } from './ui'
import { cx } from '../lib/cx'

export function ApprovalPanel({ detail, evidence }: { detail: IncidentDetail; evidence: EvidenceRow[] }) {
  const { action, investigation, recovery_policy: rp } = detail
  const policy = investigation?.policy

  if (!action) {
    return (
      <Card title="Rollback" id="approval">
        {policy?.outcome === 'blocked' ? (
          <BlockedReasons reasons={policy.reasons} />
        ) : (
          <p className="text-sm text-muted">
            {investigation ? 'No rollback proposed.' : 'Waiting for the investigation.'}
          </p>
        )}
      </Card>
    )
  }

  // Probes pinned to the target come first. Without a revision tag the prober hits the
  // service URL, so its row has no revision: show that, labelled for what it is.
  const probeRows = evidence.filter((e) => e.kind === 'probe_results')
  const pinned = probeRows.find((e) => e.revision === action.target_revision)
  const probes = pinned ?? probeRows.find((e) => e.revision === null)
  const after = detail.verification.at(-1)?.probe_results ?? []
  return (
    <Card title="Rollback" id="approval" actions={<ActionStateChip state={action.state} />}>
      <div className="space-y-5">
        <TrafficChange action={action} />
        <TargetProbes action={action} row={probes} pinned={Boolean(pinned)} after={after} />
        <Criteria rp={rp} />
        {action.state === 'PROPOSED' ? (
          <Decide action={action} incidentId={detail.incident.id} />
        ) : (
          <Outcome action={action} />
        )}
      </div>
    </Card>
  )
}

function BlockedReasons({ reasons }: { reasons: string[] }) {
  return (
    <div role="note" className="space-y-2">
      <p className="flex items-center gap-2 text-sm font-medium text-warn">
        <ShieldAlert className="size-4" aria-hidden />
        Rollback blocked by policy
      </p>
      <ul className="list-disc space-y-1 pl-5 text-sm text-fg">
        {reasons.map((r) => (
          <li key={r}>{r.replace(/^Blocked:\s*/i, '')}</li>
        ))}
      </ul>
      <p className="text-xs text-faint">A human decides what to do next; the referee won't propose a change.</p>
    </div>
  )
}

function TrafficChange({ action }: { action: Action }) {
  const revisions = Array.from(
    new Set([...action.before_traffic, ...action.after_traffic].map((t) => t.revision ?? 'LATEST')),
  )
  const pctOf = (list: TrafficEntry[], rev: string) =>
    list.filter((t) => (t.revision ?? 'LATEST') === rev).reduce((a, t) => a + t.percent, 0)
  return (
    <section aria-labelledby="change-title">
      <h3 id="change-title" className="mb-2 text-xs font-medium text-faint">
        Exact traffic change
      </h3>
      <p className="mb-3 rounded-md border border-line bg-canvas px-3 py-2 font-mono text-xs leading-relaxed text-fg">
        {action.change}
      </p>
      <table className="w-full text-sm">
        <thead className="text-xs text-faint">
          <tr>
            <th scope="col" className="pb-1 text-left font-normal">Revision</th>
            <th scope="col" className="pb-1 text-right font-normal">Now</th>
            <th scope="col" className="pb-1 text-right font-normal">After</th>
          </tr>
        </thead>
        <tbody>
          {revisions.map((rev) => {
            const before = pctOf(action.before_traffic, rev)
            const after = pctOf(action.after_traffic, rev)
            return (
              <tr key={rev} className="border-t border-line">
                <td className="py-1.5 pr-2">
                  <Mono className={cx(rev === action.target_revision ? 'text-ok' : 'text-fg')}>{rev}</Mono>
                  <div className="mt-1 flex h-1.5 overflow-hidden rounded bg-raised" aria-hidden>
                    <div className="bg-ok/80" style={{ width: `${after}%` }} />
                  </div>
                </td>
                <td className="py-1.5 text-right tabular-nums text-muted">{before}%</td>
                <td className={cx('py-1.5 text-right font-medium tabular-nums', after > before ? 'text-ok' : after < before ? 'text-bad' : 'text-fg')}>
                  {after}%
                </td>
              </tr>
            )
          })}
        </tbody>
      </table>
      <p className="mt-2 text-xs text-faint">
        Applied only if the service etag is still <Mono>{action.service_etag}</Mono>; otherwise the proposal goes stale.
      </p>
    </section>
  )
}

function TargetProbes({
  action,
  row,
  pinned,
  after,
}: {
  action: Action
  row: EvidenceRow | undefined
  pinned: boolean
  after: ProbeResult[]
}) {
  const o = row?.observations as
    | { runs: number; passes: number; consecutive_passes_at_end: number; last_status_code: number | null; last_failure_detail: string | null }
    | undefined
  return (
    <section aria-labelledby="probe-title">
      <h3 id="probe-title" className="mb-2 text-xs font-medium text-faint">
        {row && !pinned ? (
          'Probe history of the service URL'
        ) : (
          <>
            Probe history of the target <Mono>{action.target_revision}</Mono>
          </>
        )}
      </h3>
      {row && !pinned && (
        <p className="mb-2 text-xs text-faint">
          Probes are not pinned to a revision, so these runs went to whichever revision served
          the request.
        </p>
      )}
      {o ? (
        <div className="space-y-1.5">
          <div
            className="flex h-2 overflow-hidden rounded bg-raised"
            role="img"
            aria-label={`${o.passes} of ${o.runs} probes passed before the decision`}
          >
            <div className="bg-ok" style={{ width: `${(o.passes / Math.max(o.runs, 1)) * 100}%` }} />
            <div className="bg-bad" style={{ width: `${((o.runs - o.passes) / Math.max(o.runs, 1)) * 100}%` }} />
          </div>
          <p className="text-sm">
            <span className="font-medium">{o.passes}/{o.runs}</span> passed,{' '}
            <span className="text-muted">{o.consecutive_passes_at_end} in a row at the end</span>
            {o.last_status_code !== null && <span className="text-muted">, last status {o.last_status_code}</span>}
          </p>
          {o.last_failure_detail && <p className="text-xs text-bad">Last failure: {o.last_failure_detail}</p>}
        </div>
      ) : (
        <p className="text-sm text-warn">No probe ran before the decision.</p>
      )}
      {after.length > 0 && (
        <div className="mt-3">
          <p className="mb-1 text-xs text-faint">Since the rollback</p>
          <ol className="flex flex-wrap gap-1" aria-label="Probe results since the rollback">
            {after.map((p) => (
              <li
                key={p.at}
                title={`${utc(p.at)} UTC · ${p.passed ? 'passed' : 'failed'}${p.status_code ? ` · ${p.status_code}` : ''}`}
                className={cx('h-4 w-2.5 rounded-sm', p.passed ? 'bg-ok' : 'bg-bad')}
              >
                <span className="sr-only">
                  {utc(p.at)} {p.passed ? 'passed' : 'failed'}
                </span>
              </li>
            ))}
          </ol>
        </div>
      )}
    </section>
  )
}

function Criteria({ rp }: { rp: IncidentDetail['recovery_policy'] }) {
  return (
    <section aria-labelledby="criteria-title">
      <h3 id="criteria-title" className="mb-2 text-xs font-medium text-faint">
        Counts as recovered when <span className="text-faint">(recovery policy {rp.version})</span>
      </h3>
      <ul className="space-y-1 text-sm">
        <li>The last {rp.windows} one-minute windows are each under {rp.max_error_rate_pct}% 5xx</li>
        <li>At least {rp.min_requests} requests across those windows</li>
        <li>{rp.min_probe_streak} synthetic probes pass in a row on the target</li>
        <li className="text-muted">
          Judged within {rp.observation_min} minutes, after a {rp.ingestion_lag_min}-minute metrics lag; otherwise escalated
        </li>
      </ul>
    </section>
  )
}

function Decide({ action, incidentId }: { action: Action; incidentId: string }) {
  const { canDecide } = useAuth()
  const now = useNow(1000)
  const client = useQueryClient()
  const [reason, setReason] = useState('')
  const [confirming, setConfirming] = useState(false)
  const left = new Date(action.expires_at).getTime() - now
  const expired = left <= 0
  const urgent = left < 2 * 60_000

  const decide = useMutation({
    mutationFn: (decision: 'approve' | 'reject') =>
      api.decide(action.id, {
        decision,
        proposal_hash: action.proposal_hash,
        expected_version: action.version,
        reason: reason.trim(),
      }),
    onSettled: () => {
      setConfirming(false)
      void client.invalidateQueries({ queryKey: ['incident', incidentId] })
      void client.invalidateQueries({ queryKey: ['timeline', incidentId] })
      void client.invalidateQueries({ queryKey: ['incidents'] })
    },
  })

  return (
    <section aria-labelledby="decide-title" className="space-y-3 border-t border-line pt-4">
      <div className="flex items-center justify-between">
        <h3 id="decide-title" className="text-sm font-semibold">Decision</h3>
        <span
          className={cx('flex items-center gap-1.5 text-sm tabular-nums', expired ? 'text-faint' : urgent ? 'text-warn' : 'text-muted')}
          role="timer"
          aria-live={urgent ? 'polite' : 'off'}
          aria-label={expired ? 'Proposal expired' : `Expires in ${countdown(left)}`}
        >
          <Clock className="size-4" aria-hidden />
          {expired ? 'expired' : `expires in ${countdown(left)}`}
        </span>
      </div>
      {!canDecide ? (
        <p className="text-sm text-muted">Viewers can read the proposal; an operator approves or rejects it.</p>
      ) : (
        <>
          <div>
            <label htmlFor="reason" className="mb-1 block text-xs text-faint">
              Reason (recorded in the audit log)
            </label>
            <textarea
              id="reason"
              rows={2}
              maxLength={1000}
              value={reason}
              onChange={(e) => setReason(e.target.value)}
              className="w-full resize-y rounded-md border border-line-strong bg-canvas px-3 py-2 text-sm text-fg"
              placeholder="e.g. matches the canary shift; payments is healthy"
            />
          </div>
          {decide.isError && (
            <ErrorNote
              error={
                decide.error instanceof ApiError && decide.error.status === 409
                  ? new Error(`Not applied: ${decide.error.message}. The panel has been refreshed.`)
                  : decide.error
              }
            />
          )}
          {confirming ? (
            <div className="space-y-2 rounded-md border border-ok/40 bg-ok-bg p-3">
              <p className="text-sm">
                Shift traffic to <Mono className="text-ok">{action.target_revision}</Mono> now?
              </p>
              <div className="flex gap-2">
                <Button variant="primary" disabled={decide.isPending || expired} onClick={() => decide.mutate('approve')}>
                  <Check className="size-4" aria-hidden />
                  {decide.isPending ? 'Approving…' : 'Confirm rollback'}
                </Button>
                <Button variant="ghost" onClick={() => setConfirming(false)} disabled={decide.isPending}>
                  Cancel
                </Button>
              </div>
            </div>
          ) : (
            <div className="flex gap-2">
              <Button variant="primary" disabled={expired || decide.isPending} onClick={() => setConfirming(true)}>
                <Check className="size-4" aria-hidden />
                Approve
              </Button>
              <Button variant="danger" disabled={expired || decide.isPending} onClick={() => decide.mutate('reject')}>
                <Ban className="size-4" aria-hidden />
                {decide.isPending ? 'Rejecting…' : 'Reject'}
              </Button>
            </div>
          )}
        </>
      )}
    </section>
  )
}

function Outcome({ action }: { action: Action }) {
  const d = action.decision
  return (
    <section className="space-y-2 border-t border-line pt-4 text-sm">
      {d && (
        <p>
          <Badge tone={d.decision === 'approve' ? 'ok' : 'neutral'}>{d.decision === 'approve' ? 'Approved' : 'Rejected'}</Badge>{' '}
          by <span className="text-fg">{d.actor}</span> at {utc(d.decided_at, true)} UTC
          {d.reason && <span className="mt-1 block text-muted">“{d.reason}”</span>}
        </p>
      )}
      {action.applied_at && <p className="text-muted">Traffic changed at {utcDate(action.applied_at)}</p>}
      {action.state === 'EXPIRED' && <p className="text-muted">Nobody decided before the proposal expired.</p>}
      {action.error && <p className="text-bad">{humanize(action.error)}</p>}
    </section>
  )
}
