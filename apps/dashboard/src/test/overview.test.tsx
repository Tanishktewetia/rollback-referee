import { screen, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { api } from '../lib/api'
import type { Overview } from '../lib/types'
import { OverviewScreen } from '../screens/Overview'
import { renderWithProviders } from './render'

function overview(over: Partial<Overview> = {}): Overview {
  const daily = Array.from({ length: 14 }, (_, i) => ({
    day: `2026-12-${String(4 + i).padStart(2, '0')}`,
    resolved: 0,
    escalated: 0,
    active: 0,
  }))
  daily[13] = { ...daily[13], resolved: 2, escalated: 1, active: 1 }
  return {
    generated_at: '2026-12-17T16:00:00Z',
    window_days: 14,
    window_start: '2026-12-04T00:00:00Z',
    active: 1,
    awaiting_approval: 1,
    opened: 4,
    resolved: 2,
    escalated: 1,
    rollbacks_applied: 2,
    median_minutes_to_resolve: 14.5,
    pending_approvals: [
      {
        incident_id: 'inc-1',
        action_id: 'act-1',
        service: 'checkout',
        env: 'staging',
        symptom: '5xx_spike',
        target_revision: 'checkout-00041-kel',
        expires_at: new Date(Date.now() + 9 * 60_000).toISOString(),
      },
    ],
    daily,
    ...over,
  }
}

describe('overview', () => {
  afterEach(() => vi.restoreAllMocks())

  it('puts the waiting rollback first, with its countdown and a link to review it', async () => {
    vi.spyOn(api, 'overview').mockResolvedValue(overview())
    renderWithProviders(<OverviewScreen />)
    const waiting = await screen.findByRole('region', { name: '1 rollback needs a decision' })
    expect(within(waiting).getByText('checkout-00041-kel')).toBeInTheDocument()
    expect(within(waiting).getByText(/expires in [89]:\d\d/)).toBeInTheDocument()
    expect(within(waiting).getByRole('link', { name: /Review/ })).toHaveAttribute('href', '/incidents/inc-1')
  })

  it('shows the counts, links them to the matching list, and formats the median', async () => {
    vi.spyOn(api, 'overview').mockResolvedValue(overview())
    renderWithProviders(<OverviewScreen />)
    expect(await screen.findByText('14m')).toBeInTheDocument() // 14.5 minutes, whole minutes shown
    expect(screen.getByRole('link', { name: /Escalated\s*1\s*25% of opened/ })).toHaveAttribute(
      'href',
      '/incidents?filter=escalated',
    )
  })

  it('describes each day for screen readers and offers the numbers as a table', async () => {
    vi.spyOn(api, 'overview').mockResolvedValue(overview({ pending_approvals: [] }))
    renderWithProviders(<OverviewScreen />)
    expect(await screen.findByText('No rollback is waiting for a decision.')).toBeInTheDocument()
    expect(
      screen.getByLabelText('Dec 17: 4 opened, 2 resolved, 1 still active, 1 escalated'),
    ).toBeInTheDocument()
    const table = screen.getByRole('table', { hidden: true })
    expect(within(table).getAllByRole('row', { hidden: true })).toHaveLength(15)
  })
})
