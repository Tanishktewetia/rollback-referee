import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { Link } from 'react-router'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { api } from '../lib/api'
import type { IncidentSummary } from '../lib/types'
import { IncidentListScreen } from '../screens/IncidentList'
import { renderWithProviders } from './render'

const base: IncidentSummary = {
  id: '6f1c2d3e-0000-4000-8000-000000000001',
  service: 'checkout',
  env: 'staging',
  state: 'RESOLVED',
  severity: 'critical',
  symptom: '5xx_spike',
  summary: 'checkout 5xx ratio above 2% for 2 minutes',
  opened_at: '2026-12-17T10:00:00Z',
  updated_at: '2026-12-17T10:14:00Z',
  closed_signal_at: null,
  resolved_at: '2026-12-17T10:14:00Z',
  escalation_reason: null,
  active: false,
}

describe('incident list', () => {
  afterEach(() => vi.restoreAllMocks())

  it('shows how long a resolved incident took', async () => {
    vi.spyOn(api, 'incidents').mockResolvedValue({ items: [base], next_cursor: null })
    renderWithProviders(<IncidentListScreen />)
    expect(await screen.findByText('resolved in 14m')).toBeInTheDocument()
    expect(screen.getByText('1 incident shown')).toBeInTheDocument()
  })

  it('searches on the server once typing pauses, and only then', async () => {
    const list = vi.spyOn(api, 'incidents').mockResolvedValue({ items: [base], next_cursor: null })
    renderWithProviders(<IncidentListScreen />)
    await screen.findByText('resolved in 14m')
    await userEvent.type(screen.getByLabelText('Search incidents'), 'telemetry')
    await waitFor(() =>
      expect(list).toHaveBeenLastCalledWith(expect.objectContaining({ q: 'telemetry' })),
    )
    // One request for the empty search and one for the finished word, none per keystroke.
    expect(list.mock.calls.map((c) => c[0].q)).toEqual(['', 'telemetry'])
  })

  it('offers a way back when nothing matches', async () => {
    const list = vi.spyOn(api, 'incidents').mockImplementation(async ({ state }) => ({
      items: state?.includes('ESCALATED') ? [] : [base],
      next_cursor: null,
    }))
    renderWithProviders(<IncidentListScreen />)
    await screen.findByText('resolved in 14m')
    await userEvent.click(screen.getByRole('button', { name: 'Escalated' }))
    expect(await screen.findByText(/No incidents match/)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Show all incidents' }))
    expect(await screen.findByText('resolved in 14m')).toBeInTheDocument()
    expect(list).toHaveBeenLastCalledWith(expect.objectContaining({ state: [] }))
  })
  it('clears the box when the URL drops the search, e.g. from the sidebar link', async () => {
    const list = vi.spyOn(api, 'incidents').mockResolvedValue({ items: [base], next_cursor: null })
    renderWithProviders(
      <>
        <Link to="/">All incidents</Link>
        <IncidentListScreen />
      </>,
    )
    const box = screen.getByLabelText('Search incidents')
    await userEvent.type(box, 'telemetry')
    await waitFor(() => expect(list).toHaveBeenLastCalledWith(expect.objectContaining({ q: 'telemetry' })))
    await userEvent.click(screen.getByRole('link', { name: 'All incidents' }))
    await waitFor(() => expect(box).toHaveValue(''))
    await waitFor(() => expect(list).toHaveBeenLastCalledWith(expect.objectContaining({ q: '' })))
  })
})
