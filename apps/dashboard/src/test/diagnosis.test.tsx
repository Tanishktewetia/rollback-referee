import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import { Diagnosis } from '../components/Diagnosis'
import { ErrorBoundary } from '../components/ErrorBoundary'
import { EvidenceProvider } from '../components/evidence'
import { Timeline } from '../components/Timeline'
import { countdown, ago, utc } from '../lib/format'
import { detail, evidence } from './fixtures'
import { renderWithProviders } from './render'

function renderDiagnosis() {
  const d = detail()
  return renderWithProviders(
    <EvidenceProvider rows={evidence}>
      <Diagnosis inv={d.investigation} gaps={evidence.filter((e) => e.kind === 'telemetry_gap')} />
    </EvidenceProvider>,
  )
}

describe('Diagnosis', () => {
  it('splits the leading hypothesis into Supports, Contradicts and Missing', () => {
    renderDiagnosis()
    const supports = screen.getByRole('region', { name: 'Supports (2)' })
    expect(within(supports).getByText('ev-revision_metrics-3')).toBeInTheDocument()
    expect(within(supports).getByText(/6.99% of 1444 requests/)).toBeInTheDocument()
    expect(screen.getByRole('region', { name: 'Contradicts (0)' })).toHaveTextContent('None')
    const missing = screen.getByRole('region', { name: 'Missing (2)' })
    expect(within(missing).getByText('No database metrics were collected.')).toBeInTheDocument()
    expect(within(missing).getByText('error_groups: logging read failed')).toBeInTheDocument()
  })

  it('switches hypotheses', async () => {
    renderDiagnosis()
    await userEvent.click(screen.getByRole('tab', { name: /Shared dependency/ }))
    expect(screen.getByText('Unlikely: the previous revision stayed healthy.')).toBeInTheDocument()
    expect(screen.getByRole('region', { name: 'Contradicts (1)' })).toBeInTheDocument()
  })

  it('opens the raw evidence row from its ID', async () => {
    renderDiagnosis()
    await userEvent.click(screen.getAllByRole('button', { name: 'Open evidence ev-revision_metrics-3' })[0])
    const dialog = screen.getByRole('dialog')
    expect(dialog).toHaveTextContent('"errors_5xx": 101')
    expect(within(dialog).getByRole('img', { name: /checkout-00119-hzr: 7.14% over 2 minutes/ })).toBeInTheDocument()
  })
})

describe('Timeline', () => {
  it('names each step and keeps its time', () => {
    renderWithProviders(
      <Timeline
        events={[
          { at: '2026-12-15T21:33:25Z', actor: 'pubsub', event_type: 'incident_opened', details: { policy: 'checkout 5xx ratio' }, correlation_id: null },
          {
            at: '2026-12-15T21:34:47Z',
            actor: 'operator:a@example.com',
            event_type: 'action_approved',
            details: { reason: 'canary fails alone' },
            correlation_id: null,
          },
          {
            at: '2026-12-15T21:40:00Z',
            actor: 'verifier',
            event_type: 'verification_window',
            details: { start: '2026-12-15T21:35:00Z', end: '2026-12-15T21:36:00Z', requests: 123, error_rate_pct: 0, missing: false },
            correlation_id: null,
          },
        ]}
      />,
    )
    expect(screen.getByText('Alert opened the incident')).toBeInTheDocument()
    expect(screen.getByText('canary fails alone')).toBeInTheDocument()
    expect(screen.getByText('21:35–21:36: 123 requests, 0.00% 5xx')).toBeInTheDocument()
    expect(screen.getByText('21:34:47 UTC')).toBeInTheDocument()
  })
})

describe('format', () => {
  it('counts down and ages in plain units', () => {
    expect(countdown(9 * 60_000 + 5_000)).toBe('9:05')
    expect(countdown(-1)).toBe('0:00')
    const now = Date.parse('2026-12-15T22:00:00Z')
    expect(ago('2026-12-15T21:55:00Z', now)).toBe('5m ago')
    expect(ago('2026-12-15T20:30:00Z', now)).toBe('1h 30m ago')
    expect(utc('2026-12-15T21:05:09Z', true)).toBe('21:05:09')
  })
})

describe('robustness', () => {
  it('renders a report with no hypotheses instead of crashing', () => {
    const d = detail()
    d.investigation!.report!.hypotheses = []
    renderWithProviders(
      <EvidenceProvider rows={evidence}>
        <Diagnosis inv={d.investigation} gaps={[]} />
      </EvidenceProvider>,
    )
    expect(screen.getByText('The report has no hypotheses.')).toBeInTheDocument()
    expect(screen.getByText(/Recommended next step/)).toBeInTheDocument()
  })

  it('contains a crashing screen behind the error boundary', () => {
    const spy = vi.spyOn(console, 'error').mockImplementation(() => {})
    function Boom(): never {
      throw new Error('bad payload')
    }
    renderWithProviders(
      <ErrorBoundary>
        <Boom />
      </ErrorBoundary>,
    )
    expect(screen.getByRole('alert')).toHaveTextContent('bad payload')
    spy.mockRestore()
  })
})
