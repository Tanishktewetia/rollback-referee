import { useCallback, useSyncExternalStore } from 'react'

// The operator's theme choice. "system" follows the OS and keeps following it when the
// OS switches. Applied as data-theme on <html> before the first render (main.tsx), so
// there is no dark flash on a light machine; no inline script, which the CSP forbids.
export type ThemePreference = 'system' | 'light' | 'dark'
export type Theme = 'light' | 'dark'

export const THEME_KEY = 'rr.theme'
const listeners = new Set<() => void>()

function systemTheme(): Theme {
  return window.matchMedia?.('(prefers-color-scheme: light)').matches ? 'light' : 'dark'
}

export function readPreference(): ThemePreference {
  const v = localStorage.getItem(THEME_KEY)
  return v === 'light' || v === 'dark' ? v : 'system'
}

export function resolveTheme(pref: ThemePreference): Theme {
  return pref === 'system' ? systemTheme() : pref
}

export function applyTheme(pref: ThemePreference = readPreference()): Theme {
  const theme = resolveTheme(pref)
  document.documentElement.dataset.theme = theme
  return theme
}

export function setPreference(pref: ThemePreference): void {
  if (pref === 'system') localStorage.removeItem(THEME_KEY)
  else localStorage.setItem(THEME_KEY, pref)
  applyTheme(pref)
  listeners.forEach((l) => l())
}

/** Call once at startup: applies the theme and follows OS changes while on "system". */
export function initTheme(): void {
  applyTheme()
  window.matchMedia?.('(prefers-color-scheme: light)').addEventListener('change', () => {
    if (readPreference() === 'system') {
      applyTheme('system')
      listeners.forEach((l) => l())
    }
  })
}

function subscribe(l: () => void): () => void {
  listeners.add(l)
  return () => listeners.delete(l)
}

export function useTheme(): {
  preference: ThemePreference
  theme: Theme
  setPreference: (p: ThemePreference) => void
} {
  const preference = useSyncExternalStore(subscribe, readPreference)
  const theme = useSyncExternalStore(subscribe, () => resolveTheme(readPreference()))
  const set = useCallback((p: ThemePreference) => setPreference(p), [])
  return { preference, theme, setPreference: set }
}
