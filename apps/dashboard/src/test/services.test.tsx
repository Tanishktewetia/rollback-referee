import { screen, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { api } from '../lib/api'
import type { ServiceActivity } from '../lib/types'
import { ServicesScreen } from '../screens/Services'
import { renderWithProviders } from './render'

const svc = (over: Partial<ServiceActivity>): ServiceActivity => ({
  id: crypto.randomUUID(),
  name: 'checkout',
  env: 'staging',
  project: 'rr-staging',
  region: 'us-central1',
  owner: 'payments-team',
  rollback_enabled: true,
  probe_configured: true,
  policy_version: 'v1',
  active_incidents: 0,
  incidents_in_window: 0,
  rollbacks_in_window: 0,
  last_incident_at: null,
  ...over,
})

describe('services', () => {
  afterEach(() => vi.restoreAllMocks())

  it('flags open incidents and missing safeguards, and links to the service incidents', async () => {
    vi.spyOn(api, 'services').mockResolvedValue([
      svc({ name: 'checkout', active_incidents: 2, incidents_in_window: 5 }),
      svc({ name: 'payments', rollback_enabled: false, probe_configured: false, owner: '' }),
    ])
    renderWithProviders(<ServicesScreen />)
    const [checkout, payments] = await screen.findAllByRole('listitem')
    expect(within(checkout).getByText('2 active')).toBeInTheDocument()
    expect(within(checkout).getByRole('link', { name: /Incidents for checkout/ })).toHaveAttribute(
      'href',
      '/incidents?q=checkout',
    )
    expect(within(payments).getByText('No open incident')).toBeInTheDocument()
    expect(within(payments).getByText('disabled')).toBeInTheDocument()
    expect(within(payments).getByText('none')).toBeInTheDocument()
    expect(within(payments).getByText('never')).toBeInTheDocument()
  })
})
