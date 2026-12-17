import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApprovalBanner } from '../components/ApprovalBanner'
import { NOTIFY_KEY } from '../lib/alerts'
import { api } from '../lib/api'
import type { Overview, PendingApproval } from '../lib/types'
import { SettingsScreen } from '../screens/Settings'

vi.mock('../lib/session', () => ({
  authMode: 'dev',
  useAuth: () => ({
    me: { subject: 'op-1', email: 'oncall@example.com', role: 'operator' },
    signOut: vi.fn(),
  }),
}))

const shown: { title: string; options?: NotificationOptions }[] = []
class FakeNotification {
  static permission: NotificationPermission = 'default'
  static requestPermission = vi.fn(async () => {
    FakeNotification.permission = 'granted'
    return 'granted' as NotificationPermission
  })
  onclick: (() => void) | null = null
  constructor(title: string, options?: NotificationOptions) {
    shown.push({ title, options })
  }
  close() {}
}

const pending = (id: string): PendingApproval => ({
  incident_id: `inc-${id}`,
  action_id: `act-${id}`,
  service: 'checkout',
  env: 'staging',
  symptom: '5xx_spike',
  target_revision: 'checkout-00041-kel',
  expires_at: new Date(Date.now() + 9 * 60_000).toISOString(),
})

const overview = (p: PendingApproval[]) => ({ pending_approvals: p }) as unknown as Overview

function renderAt(path: string, ui: React.ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return {
    client,
    ...render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={[path]}>{ui}</MemoryRouter>
      </QueryClientProvider>,
    ),
  }
}

describe('approval alerts', () => {
  beforeEach(() => {
    shown.length = 0
    FakeNotification.permission = 'default'
    vi.stubGlobal('Notification', FakeNotification)
    localStorage.clear()
  })
  afterEach(() => {
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it('shows the soonest waiting rollback on other pages, not on the overview', async () => {
    vi.spyOn(api, 'overview').mockResolvedValue(overview([pending('a'), pending('b')]))
    renderAt('/audit', <ApprovalBanner />)
    const banner = await screen.findByRole('region', { name: 'Rollback waiting for a decision' })
    expect(banner).toHaveTextContent('checkout rollback needs a decision (+1 more)')
    expect(screen.getByRole('link', { name: /Review/ })).toHaveAttribute('href', '/incidents/inc-a')

    const other = renderAt('/overview', <ApprovalBanner />)
    await waitFor(() => expect(api.overview).toHaveBeenCalledTimes(2))
    expect(other.container).toBeEmptyDOMElement()
  })

  it('notifies once for a proposal that appears later, only when switched on', async () => {
    FakeNotification.permission = 'granted'
    localStorage.setItem(NOTIFY_KEY, 'on')
    vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden')
    const fetch = vi.spyOn(api, 'overview').mockResolvedValue(overview([pending('a')]))
    const { client } = renderAt('/incidents', <ApprovalBanner />)
    await screen.findByRole('region')
    expect(shown).toEqual([]) // already open at load: the banner covers it

    fetch.mockResolvedValue(overview([pending('a'), pending('b')]))
    await act(() => client.invalidateQueries({ queryKey: ['overview'] }))
    await waitFor(() => expect(shown).toHaveLength(1))
    expect(shown[0].title).toBe('checkout: rollback needs a decision')
    expect(shown[0].options?.tag).toBe('act-b')

    await act(() => client.invalidateQueries({ queryKey: ['overview'] }))
    expect(shown).toHaveLength(1)
  })

  it('keeps the banner when the browser refuses to build a notification', async () => {
    FakeNotification.permission = 'granted'
    localStorage.setItem(NOTIFY_KEY, 'on')
    vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden')
    // Chrome on Android: Notification exists but its constructor throws.
    class Throwing extends FakeNotification {
      constructor() {
        super('')
        throw new TypeError('Illegal constructor')
      }
    }
    vi.stubGlobal('Notification', Throwing)
    const fetch = vi.spyOn(api, 'overview').mockResolvedValue(overview([pending('a')]))
    const { client } = renderAt('/incidents', <ApprovalBanner />)
    await screen.findByRole('region')
    fetch.mockResolvedValue(overview([pending('a'), pending('b')]))
    await act(() => client.invalidateQueries({ queryKey: ['overview'] }))
    await waitFor(() => expect(screen.getByRole('region')).toHaveTextContent('(+1 more)'))
  })

  it('asks the browser for permission only when the operator turns it on', async () => {
    vi.spyOn(api, 'overview').mockResolvedValue(overview([]))
    renderAt('/settings', <SettingsScreen />)
    expect(screen.getByText('Off.')).toBeInTheDocument()
    expect(FakeNotification.requestPermission).not.toHaveBeenCalled()
    await userEvent.click(screen.getByRole('button', { name: 'Turn on' }))
    expect(await screen.findByText('On in this browser.')).toBeInTheDocument()
    expect(localStorage.getItem(NOTIFY_KEY)).toBe('on')
    await userEvent.click(screen.getByRole('button', { name: 'Turn off' }))
    expect(await screen.findByText('Off.')).toBeInTheDocument()
  })
})
