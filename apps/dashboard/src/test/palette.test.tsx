import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useState } from 'react'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'
import { CommandPalette } from '../components/CommandPalette'
import { api } from '../lib/api'
import { usePaletteShortcut } from '../lib/hooks'
import { readPreference } from '../lib/theme'

vi.mock('../lib/session', () => ({ useAuth: () => ({ signOut: vi.fn() }) }))

beforeAll(() => {
  // jsdom has <dialog> but not its modal methods.
  HTMLDialogElement.prototype.showModal ??= function (this: HTMLDialogElement) {
    this.setAttribute('open', '')
  }
  Element.prototype.scrollIntoView ??= () => {}
  HTMLDialogElement.prototype.close ??= function (this: HTMLDialogElement) {
    this.removeAttribute('open')
    this.dispatchEvent(new Event('close'))
  }
})

function Where() {
  return <p data-testid="where">{useLocation().pathname}</p>
}

function Harness() {
  const [open, setOpen] = useState(false)
  usePaletteShortcut(() => setOpen(true))
  return (
    <>
      <CommandPalette open={open} onClose={() => setOpen(false)} />
      <Routes>
        <Route path="*" element={<Where />} />
      </Routes>
    </>
  )
}

function renderPalette() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={['/overview']}>
        <Harness />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

describe('command palette', () => {
  afterEach(() => {
    vi.restoreAllMocks()
    localStorage.clear()
  })

  it('opens on Ctrl+K, narrows pages as you type and goes to the chosen one', async () => {
    renderPalette()
    await userEvent.keyboard('{Control>}k{/Control}')
    const box = screen.getByRole('combobox', { name: /Search pages/ })
    expect(box).toHaveFocus()
    await userEvent.type(box, 'aud')
    expect(screen.getAllByRole('option', { hidden: true }).map((o) => o.textContent)).toEqual(['Audit log'])
    await userEvent.keyboard('{Enter}')
    expect(screen.getByTestId('where')).toHaveTextContent('/audit')
  })

  it('finds incidents on the server and moves through results with the arrow keys', async () => {
    const search = vi.spyOn(api, 'incidents').mockResolvedValue({
      items: [
        {
          id: 'f733c94c-0000-4000-8000-000000000001',
          service: 'checkout',
          env: 'staging',
          state: 'VERIFYING',
          severity: 'critical',
          symptom: '5xx_spike',
          summary: '',
          opened_at: new Date().toISOString(),
          updated_at: new Date().toISOString(),
          closed_signal_at: null,
          resolved_at: null,
          escalation_reason: null,
          active: true,
        },
      ],
      next_cursor: null,
    })
    renderPalette()
    await userEvent.keyboard('{Meta>}k{/Meta}')
    await userEvent.type(screen.getByRole('combobox'), 'f733')
    await screen.findByText('checkout · 5xx spike')
    expect(search).toHaveBeenLastCalledWith({ q: 'f733', limit: 6 })
    await userEvent.keyboard('{ArrowDown}{ArrowUp}{Enter}')
    await waitFor(() =>
      expect(screen.getByTestId('where')).toHaveTextContent('/incidents/f733c94c-0000-4000-8000-000000000001'),
    )
  })

  it('switches the theme from the keyboard', async () => {
    renderPalette()
    await userEvent.keyboard('{Control>}k{/Control}')
    await userEvent.type(screen.getByRole('combobox'), 'theme: dark{Enter}')
    expect(readPreference()).toBe('dark')
  })
})
