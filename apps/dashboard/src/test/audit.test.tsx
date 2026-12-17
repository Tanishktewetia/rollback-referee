import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../lib/api'
import type { AuditRow } from '../lib/types'
import { AuditLogScreen } from '../screens/AuditLog'
import { renderWithProviders } from './render'

const row: AuditRow = {
  seq: 42,
  at: '2026-12-17T16:02:23Z',
  actor: 'operator:oncall@example.com',
  event_type: 'action_approved',
  incident_id: '15087a36-0000-4000-8000-000000000001',
  service: 'checkout',
  correlation_id: null,
  details: { reason: 'canary fails alone', action_id: 'act-1' },
}

describe('audit log', () => {
  beforeEach(() => {
    vi.spyOn(api, 'auditTypes').mockResolvedValue(['action_approved', 'incident_opened'])
    vi.spyOn(api, 'services').mockResolvedValue([])
  })
  afterEach(() => vi.restoreAllMocks())

  it('shows who did what, with the reason and a link to the incident', async () => {
    vi.spyOn(api, 'audit').mockResolvedValue({ items: [row], next_cursor: null })
    renderWithProviders(<AuditLogScreen />)
    expect(await screen.findByText('Action approved', { selector: 'div' })).toBeInTheDocument()
    expect(screen.getAllByText('oncall@example.com')[0]).toBeInTheDocument()
    expect(screen.getByText(/reason: canary fails alone/)).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /15087a36/ })).toHaveAttribute(
      'href',
      `/incidents/${row.incident_id}`,
    )
  })

  it('filters by event type and by actor once typing pauses, and clears both', async () => {
    const audit = vi.spyOn(api, 'audit').mockResolvedValue({ items: [row], next_cursor: null })
    renderWithProviders(<AuditLogScreen />)
    await screen.findByText('Action approved', { selector: 'div' })
    await screen.findByRole('option', { name: 'Incident opened' })
    await userEvent.selectOptions(screen.getByLabelText('Event type'), 'incident_opened')
    await userEvent.type(screen.getByLabelText('Actor'), 'oncall')
    await waitFor(() =>
      expect(audit).toHaveBeenLastCalledWith(
        expect.objectContaining({ event_type: 'incident_opened', actor: 'oncall' }),
        null,
      ),
    )
    // One request per settled filter, none per keystroke.
    expect(audit.mock.calls.filter(([f]) => f.actor && f.actor !== 'oncall')).toEqual([])
    await userEvent.click(screen.getByRole('button', { name: 'Clear filters' }))
    await waitFor(() => expect(screen.getByLabelText('Actor')).toHaveValue(''))
    expect(screen.getByLabelText('Event type')).toHaveValue('')
  })

  it('exports the filtered log as CSV', async () => {
    vi.spyOn(api, 'audit').mockResolvedValue({ items: [row], next_cursor: null })
    const csv = vi.spyOn(api, 'auditCsv').mockResolvedValue('seq,at\n42,2026-12-17\n')
    const create = vi.fn(() => 'blob:audit')
    Object.assign(URL, { createObjectURL: create, revokeObjectURL: vi.fn() })
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    renderWithProviders(<AuditLogScreen />)
    await userEvent.click(await screen.findByRole('button', { name: /Export CSV/ }))
    await waitFor(() => expect(click).toHaveBeenCalled())
    expect(csv).toHaveBeenCalledWith({ event_type: '', actor: '', service: '' })
    expect(create).toHaveBeenCalled()
  })
})
