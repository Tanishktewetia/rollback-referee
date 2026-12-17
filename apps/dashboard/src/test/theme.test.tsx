import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ThemeSwitch } from '../components/ThemeSwitch'
import { THEME_KEY, applyTheme, readPreference } from '../lib/theme'

function mockSystem(light: boolean) {
  vi.stubGlobal(
    'matchMedia',
    vi.fn((q: string) => ({
      matches: light && q.includes('light'),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    })),
  )
}

describe('theme', () => {
  beforeEach(() => localStorage.clear())
  afterEach(() => vi.unstubAllGlobals())

  it('follows the operating system until the operator picks a theme', () => {
    mockSystem(true)
    expect(readPreference()).toBe('system')
    expect(applyTheme()).toBe('light')
    expect(document.documentElement.dataset.theme).toBe('light')
  })

  it('keeps an explicit choice across reloads and clears it on "system"', async () => {
    mockSystem(false)
    render(<ThemeSwitch />)
    expect(screen.getByRole('radio', { name: 'System' })).toBeChecked()

    await userEvent.click(screen.getByRole('radio', { name: 'Light' }))
    expect(localStorage.getItem(THEME_KEY)).toBe('light')
    expect(document.documentElement.dataset.theme).toBe('light')
    expect(screen.getByRole('radio', { name: 'Light' })).toBeChecked()

    await userEvent.click(screen.getByRole('radio', { name: 'System' }))
    expect(localStorage.getItem(THEME_KEY)).toBeNull()
    expect(document.documentElement.dataset.theme).toBe('dark')
  })

  it('gives two switches on one page separate radio groups', () => {
    mockSystem(false)
    render(
      <>
        <ThemeSwitch />
        <ThemeSwitch />
      </>,
    )
    const names = new Set(screen.getAllByRole('radio').map((r) => r.getAttribute('name')))
    expect(names.size).toBe(2)
    expect(screen.getAllByRole('radio', { checked: true })).toHaveLength(2)
  })
})
