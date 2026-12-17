import { screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import { IncidentDetailScreen } from '../screens/IncidentDetail'
import { detail } from './fixtures'
import { renderWithProviders } from './render'

vi.mock('../lib/session', () => ({ useAuth: () => ({ canDecide: false }) }))
vi.mock('../lib/api', async (importOriginal) => {
  const real = await importOriginal<typeof import('../lib/api')>()
  const { detail, evidence } = await import('./fixtures')
  const d = detail()
  return {
    ...real,
    api: {
      ...real.api,
      incident: async () => ({
        ...d,
        incident: {
          ...d.incident,
          active: false,
          opened_at: '2026-12-15T21:30:00Z',
          resolved_at: '2026-12-15T21:44:30Z',
        },
      }),
      timeline: async () => [],
      evidence: async () => evidence,
    },
  }
})

describe('incident header', () => {
  it('shows how long the incident took and copies the full id', async () => {
    const user = userEvent.setup()
    const write = vi.spyOn(navigator.clipboard, 'writeText').mockResolvedValue()
    renderWithProviders(<IncidentDetailScreen tab="overview" />)
    expect(await screen.findByText('resolved in 14m')).toBeInTheDocument()
    const id = detail().incident.id
    await user.click(screen.getByRole('button', { name: /Copy incident id/ }))
    expect(write).toHaveBeenCalledWith(id)
    expect(await screen.findByText('Incident id copied')).toBeInTheDocument()
  })
})
