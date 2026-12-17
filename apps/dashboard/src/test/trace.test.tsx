import { render, screen, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { DecisionTrace } from '../components/DecisionTrace'
import { buildTrace, type Stage } from '../lib/trace'
import type { IncidentDetail, TimelineEvent } from '../lib/types'
import { detail } from './fixtures'

const OPENED = '2026-12-15T21:28:00Z'
const PROPOSED = '2026-12-15T21:33:31Z'
const NOW = new Date('2026-12-15T21:35:31Z').getTime()

function ev(event_type: string, at: string, details: Record<string, unknown> = {}): TimelineEvent {
  return { event_type, at, details, actor: 'worker', correlation_id: null }
}

const CHECKS = [
  { gate: 'scope', ok: true, facts: [{ label: 'Environment', observed: 'staging', required: 'staging' }], problems: [] },
  {
    gate: 'revision_signal',
    ok: false,
    facts: [{ label: 'Suspect vs previous', observed: '1.1x', required: '5x+' }],
    problems: ['Blocked: suspect error rate 15.30% is not 5x the previous revision’s 13.90%'],
  },
]

const base: TimelineEvent[] = [
  ev('incident_opened', OPENED, { policy: 'checkout 5xx ratio' }),
  ev('investigation_started', '2026-12-15T21:33:26Z', { investigation_id: 'inv-1' }),
  ev('investigation_completed', PROPOSED, { investigation_id: 'inv-1' }),
]
const eligible = ev('policy_evaluated', PROPOSED, {
  investigation_id: 'inv-1',
  outcome: 'eligible',
  passed: ['scope'],
  reasons: [],
  checks: [CHECKS[0]],
})
const proposed = ev('action_proposed', PROPOSED, { action_id: 'act-1' })

function stage(stages: Stage[], id: Stage['id']): Stage {
  return stages.find((s) => s.id === id)!
}

function escalated(overrides: Partial<IncidentDetail> = {}): IncidentDetail {
  const d = detail()
  return {
    ...d,
    incident: { ...d.incident, state: 'ESCALATED', active: false, escalation_reason: 'Blocked by policy' },
    action: null,
    ...overrides,
  }
}

describe('decision trace', () => {
  it('waits on the operator while a proposal is open', () => {
    const d = detail()
    d.action!.expires_at = '2026-12-15T21:43:31Z'
    const stages = buildTrace(d, [...base, eligible, proposed], [], NOW)
    expect(stages.map((s) => [s.id, s.status])).toEqual([
      ['alert', 'done'],
      ['evidence', 'done'],
      ['model', 'done'],
      ['policy', 'done'],
      ['proposal', 'done'],
      ['decision', 'active'],
      ['execution', 'waiting'],
      ['verification', 'waiting'],
      ['outcome', 'waiting'],
    ])
    expect(stage(stages, 'decision').summary).toBe('Waiting for an operator, 8m left')
    expect(stage(stages, 'proposal').facts).toContainEqual({ label: 'Decision window', observed: '10m', required: null })
  })

  it('names the gate and the number that blocked a rollback', () => {
    const blocked = ev('policy_evaluated', PROPOSED, {
      investigation_id: 'inv-1',
      outcome: 'blocked',
      passed: ['scope'],
      reasons: [CHECKS[1].problems[0]],
      checks: CHECKS,
    })
    const stages = buildTrace(escalated(), [...base, blocked, ev('incident_escalated', PROPOSED)], [], NOW)
    expect(stage(stages, 'policy')).toMatchObject({ status: 'failed', summary: '1 of 2 gates blocked the rollback' })
    expect(stage(stages, 'proposal')).toMatchObject({ status: 'skipped', summary: 'Nothing proposed: the policy blocked it' })
    expect(stage(stages, 'outcome').status).toBe('failed')

    render(<DecisionTrace stages={stages} openedAt={OPENED} attempt={1} />)
    expect(screen.getByText(/Stopped at policy gates/)).toBeInTheDocument()
    const gate = screen.getByText('Revision signal').closest('li')!
    expect(within(gate).getByText('blocked')).toBeInTheDocument()
    // The threshold is in the row twice, one copy per breakpoint; CSS shows one of them.
    expect(within(gate).getByRole('row', { name: /^Suspect vs previous 1\.1x/ })).toHaveTextContent(/1\.1x.*need 5x\+/)
  })

  it('falls back to the recorded reasons for incidents decided before gates kept their numbers', () => {
    const old = ev('policy_evaluated', PROPOSED, {
      investigation_id: 'inv-1',
      outcome: 'blocked',
      passed: ['scope', 'telemetry', 'target_health', 'compatibility', 'runbook', 'no_concurrent_change'],
      reasons: ['Blocked: report names no suspect revision'],
    })
    const stages = buildTrace(escalated(), [...base, old], [], NOW)
    const policy = stage(stages, 'policy')
    expect(policy.gates?.filter((g) => !g.ok).map((g) => g.gate)).toEqual(['diagnosis', 'revision_signal'])
    expect(policy.unattributed).toEqual(['Blocked: report names no suspect revision'])

    render(<DecisionTrace stages={stages} openedAt={OPENED} attempt={2} />)
    expect(screen.getByText(/decided before gates recorded their measurements/)).toBeInTheDocument()
    expect(screen.getByText(/Showing attempt 2/)).toBeInTheDocument()
  })

  it('follows an approved rollback through execution and verification to resolved', () => {
    const d = detail()
    d.incident = { ...d.incident, state: 'RESOLVED', active: false, resolved_at: '2026-12-15T21:45:00Z' }
    d.action = {
      ...d.action!,
      state: 'APPLIED',
      expires_at: '2026-12-15T21:43:31Z',
      decision: { decision: 'approve', actor: 'operator:sre@example.com', reason: null, decided_at: '2026-12-15T21:34:30Z' },
    }
    d.verification = [
      {
        id: 'run-1',
        action_id: 'act-1',
        outcome: 'recovered',
        windows: [
          { start: '2026-12-15T21:36:00Z', end: '2026-12-15T21:37:00Z', requests: 125, errors: 0, missing: false, error_rate_pct: 0 },
          { start: '2026-12-15T21:37:00Z', end: '2026-12-15T21:38:00Z', requests: 121, errors: 2, missing: false, error_rate_pct: 1.65 },
        ],
        probe_results: [],
        reasons: ['last 3 confirmed windows under 1.00%'],
        observe_from: '2026-12-15T21:35:00Z',
        deadline_at: '2026-12-15T21:48:00Z',
        started_at: '2026-12-15T21:35:00Z',
        finished_at: '2026-12-15T21:44:00Z',
      },
    ]
    const events = [
      ...base,
      eligible,
      proposed,
      ev('execution_started', '2026-12-15T21:34:31Z', { action_id: 'act-1' }),
      ev('action_applied', '2026-12-15T21:34:33Z', { action_id: 'act-1', change: d.action.change, operation: 'operations/1' }),
      ev('incident_resolved', '2026-12-15T21:45:00Z', { reason: 'recovery policy passed' }),
    ]
    const stages = buildTrace(d, events, [], NOW)
    expect(stages.every((s) => s.status === 'done')).toBe(true)
    expect(stage(stages, 'decision')).toMatchObject({ summary: 'Approved by sre@example.com' })
    expect(stage(stages, 'decision').facts[0].observed).toBe('59s of the 10m window')
    expect(stage(stages, 'execution').facts).toContainEqual({ label: 'Took', observed: '2s', required: null })
    expect(stage(stages, 'outcome').summary).toBe('Resolved in 17m')

    render(<DecisionTrace stages={stages} openedAt={OPENED} attempt={1} />)
    expect(screen.getByText('Every stage completed.')).toBeInTheDocument()
    const windows = screen.getByRole('list', { name: 'Verification windows' })
    expect(within(windows).getByText('0.00%')).toBeInTheDocument()
    expect(within(windows).getByText('1.65%')).toHaveClass('text-bad')
  })

  it('stops at the human decision when the proposal expires', () => {
    const d = escalated({
      action: { ...detail().action!, state: 'EXPIRED', expires_at: '2026-12-15T21:43:31Z' },
    })
    const events = [
      ...base,
      eligible,
      proposed,
      ev('action_expired', '2026-12-15T21:43:31Z', { action_id: 'act-1' }),
      ev('incident_escalated', '2026-12-15T21:43:31Z'),
    ]
    const stages = buildTrace(d, events, [], NOW)
    expect(stage(stages, 'decision')).toMatchObject({
      status: 'failed',
      summary: 'Nobody decided within 10m; the proposal expired',
    })
    expect(['execution', 'verification'].map((id) => stage(stages, id as Stage['id']).status)).toEqual([
      'skipped',
      'skipped',
    ])
  })

  it('keeps a re-investigation apart from the attempt before it', () => {
    // Attempt 1 proposed a rollback that expired; attempt 2 was blocked. The detail still
    // carries attempt 1's action, because it is the incident's latest one.
    const d = escalated({
      action: { ...detail().action!, state: 'EXPIRED', expires_at: '2026-12-15T21:43:31Z' },
      investigation: { ...detail().investigation!, id: 'inv-2', attempt: 2 },
    })
    const events = [
      ...base,
      eligible,
      proposed,
      ev('action_expired', '2026-12-15T21:43:31Z', { action_id: 'act-1' }),
      ev('incident_escalated', '2026-12-15T21:43:31Z'),
      ev('investigation_requested', '2026-12-15T21:50:00Z', { investigation_id: 'inv-2', attempt: 2 }),
      ev('investigation_completed', '2026-12-15T21:51:00Z', { investigation_id: 'inv-2' }),
      ev('policy_evaluated', '2026-12-15T21:51:00Z', {
        investigation_id: 'inv-2',
        outcome: 'blocked',
        passed: ['scope'],
        reasons: [CHECKS[1].problems[0]],
        checks: CHECKS,
      }),
      ev('incident_escalated', '2026-12-15T21:51:00Z'),
    ]
    const stages = buildTrace(d, events, [], NOW)
    expect(['policy', 'proposal', 'decision', 'execution'].map((id) => stage(stages, id as Stage['id']).status)).toEqual([
      'failed',
      'skipped',
      'skipped',
      'skipped',
    ])
  })

  it('says no proposal was needed when the alert closed first', () => {
    const d = detail()
    d.incident = { ...d.incident, state: 'RESOLVED', active: false, resolved_at: '2026-12-15T21:45:00Z' }
    d.action = null
    const events = [
      ...base,
      eligible,
      ev('verification_requested', PROPOSED, { reason: 'alert closed before any action' }),
    ]
    expect(stage(buildTrace(d, events, [], NOW), 'proposal')).toMatchObject({
      status: 'skipped',
      summary: 'Not needed: the alert closed before a rollback was proposed',
    })
  })
})
