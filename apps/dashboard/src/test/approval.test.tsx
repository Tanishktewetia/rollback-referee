import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ApprovalPanel } from '../components/ApprovalPanel'
import { ApiError, api } from '../lib/api'
import { detail, evidence } from './fixtures'
import { renderWithProviders } from './render'

const auth = vi.hoisted(() => ({ canDecide: true }))
vi.mock('../lib/session', () => ({ useAuth: () => auth }))

describe('ApprovalPanel', () => {
  beforeEach(() => {
    auth.canDecide = true
    vi.restoreAllMocks()
  })

  it('shows the literal traffic change, target probes and recovery criteria', () => {
    renderWithProviders(<ApprovalPanel detail={detail()} evidence={evidence} />)
    expect(screen.getByText('checkout-00119-hzr: 75% -> 0%, checkout-00118-qmt: 25% -> 100%')).toBeInTheDocument()
    expect(screen.getByText('32/32')).toBeInTheDocument()
    expect(screen.getByText(/each under 1% 5xx/)).toBeInTheDocument()
    expect(screen.getByRole('timer')).toHaveTextContent(/expires in [89]:\d\d/)
  })

  it('needs a confirmation, then sends the hash and version it was shown', async () => {
    const decide = vi.spyOn(api, 'decide').mockResolvedValue({
      action_id: 'act-1',
      decision: 'approve',
      action_state: 'APPROVED',
      actor: 'operator:me',
      decided_at: '2026-12-15T21:34:47Z',
    })
    renderWithProviders(<ApprovalPanel detail={detail()} evidence={evidence} />)
    await userEvent.type(screen.getByLabelText(/Reason/), 'canary fails alone')
    await userEvent.click(screen.getByRole('button', { name: 'Approve' }))
    expect(decide).not.toHaveBeenCalled()
    await userEvent.click(screen.getByRole('button', { name: /Confirm rollback/ }))
    expect(decide).toHaveBeenCalledWith('act-1', {
      decision: 'approve',
      proposal_hash: 'a'.repeat(64),
      expected_version: 1,
      reason: 'canary fails alone',
    })
  })

  it('says why when the API refuses a stale decision', async () => {
    vi.spyOn(api, 'decide').mockRejectedValue(new ApiError(409, 'action version is 2, not 1'))
    renderWithProviders(<ApprovalPanel detail={detail()} evidence={evidence} />)
    await userEvent.click(screen.getByRole('button', { name: 'Reject' }))
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('action version is 2, not 1'))
  })

  it('replaces the buttons with the policy reasons when blocked', () => {
    const d = detail({ action: null })
    d.investigation!.policy = { outcome: 'blocked', reasons: ['Blocked: errors on every serving revision'] }
    renderWithProviders(<ApprovalPanel detail={d} evidence={evidence} />)
    expect(screen.getByText('Rollback blocked by policy')).toBeInTheDocument()
    expect(screen.getByText('errors on every serving revision')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Approve' })).not.toBeInTheDocument()
  })

  it("won't let a viewer decide", () => {
    auth.canDecide = false
    renderWithProviders(<ApprovalPanel detail={detail()} evidence={evidence} />)
    expect(screen.queryByRole('button', { name: 'Approve' })).not.toBeInTheDocument()
    expect(screen.getByText(/an operator approves or rejects it/)).toBeInTheDocument()
  })

  it('disables the decision once the proposal has expired', () => {
    const d = detail()
    d.action!.expires_at = new Date(Date.now() - 1000).toISOString()
    renderWithProviders(<ApprovalPanel detail={d} evidence={evidence} />)
    expect(screen.getByRole('button', { name: 'Approve' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Reject' })).toBeDisabled()
    expect(screen.getByRole('timer')).toHaveTextContent('expired')
  })
  it('falls back to probes of the service URL, and says they are not pinned', () => {
    const unpinned = evidence.map((e) =>
      e.kind === 'probe_results'
        ? { ...e, revision: null, observations: { ...e.observations, runs: 8, passes: 7 } }
        : e,
    )
    renderWithProviders(<ApprovalPanel detail={detail()} evidence={unpinned} />)
    expect(screen.getByText('Probe history of the service URL')).toBeInTheDocument()
    expect(screen.getByText(/not pinned to a revision/)).toBeInTheDocument()
    expect(screen.getByText('7/8')).toBeInTheDocument()
  })

  it('says so when no probe ran at all', () => {
    const none = evidence.filter((e) => e.kind !== 'probe_results')
    renderWithProviders(<ApprovalPanel detail={detail()} evidence={none} />)
    expect(screen.getByText('No probe ran before the decision.')).toBeInTheDocument()
  })
})
