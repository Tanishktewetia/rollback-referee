import { Badge, type Tone } from './ui'
import type { ActionState, IncidentState, VerificationRun } from '../lib/types'

const incidentTone: Record<IncidentState, Tone> = {
  OPEN: 'info',
  INVESTIGATING: 'info',
  AWAITING_APPROVAL: 'warn',
  REMEDIATING: 'accent',
  VERIFYING: 'accent',
  RESOLVED: 'ok',
  ESCALATED: 'bad',
}

const incidentLabel: Record<IncidentState, string> = {
  OPEN: 'Open',
  INVESTIGATING: 'Investigating',
  AWAITING_APPROVAL: 'Awaiting approval',
  REMEDIATING: 'Remediating',
  VERIFYING: 'Verifying',
  RESOLVED: 'Resolved',
  ESCALATED: 'Escalated',
}

export function IncidentStateChip({ state }: { state: IncidentState }) {
  return <Badge tone={incidentTone[state]}>{incidentLabel[state]}</Badge>
}

const actionTone: Record<ActionState, Tone> = {
  PROPOSED: 'warn',
  APPROVED: 'info',
  EXECUTING: 'accent',
  APPLIED: 'ok',
  REJECTED: 'neutral',
  EXPIRED: 'neutral',
  STALE: 'bad',
  FAILED: 'bad',
  UNKNOWN: 'warn',
}

export function ActionStateChip({ state }: { state: ActionState }) {
  return <Badge tone={actionTone[state]}>{state.toLowerCase()}</Badge>
}

const verificationText: Record<NonNullable<VerificationRun['outcome']>, [Tone, string]> = {
  pending: ['accent', 'watching'],
  recovered: ['ok', 'recovered'],
  recovery_failed: ['bad', 'recovery failed'],
  inconclusive_low_traffic: ['warn', 'cannot confirm: low traffic'],
  telemetry_unavailable: ['warn', 'cannot confirm: telemetry'],
}

export function VerificationChip({ outcome }: { outcome: VerificationRun['outcome'] }) {
  const [tone, text] = verificationText[outcome ?? 'pending']
  return <Badge tone={tone}>{text}</Badge>
}
