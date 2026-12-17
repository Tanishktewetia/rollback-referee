import { useIsFetching } from '@tanstack/react-query'
import { Boxes, ChevronRight, ScrollText, Search, Settings, LayoutDashboard, LogOut, Menu, RotateCcw, Siren, X } from 'lucide-react'
import { useCallback, useEffect, useRef, useState } from 'react'
import { Link, NavLink, Outlet, useLocation } from 'react-router'
import { ErrorBoundary } from './ErrorBoundary'
import { ApprovalBanner } from './ApprovalBanner'
import { CommandPalette } from './CommandPalette'
import { usePaletteShortcut } from '../lib/hooks'
import { ThemeSwitch } from './ThemeSwitch'
import { useAuth } from '../lib/session'
import { Badge, Button } from './ui'
import { cx } from '../lib/cx'

// Sidebar entries. A page appears here only once it exists.
const NAV = [
  { to: '/overview', label: 'Overview', Icon: LayoutDashboard },
  { to: '/incidents', label: 'Incidents', Icon: Siren },
  { to: '/services', label: 'Services', Icon: Boxes },
  { to: '/audit', label: 'Audit log', Icon: ScrollText },
  { to: '/settings', label: 'Settings', Icon: Settings },
]

function Brand() {
  return (
    <Link to="/incidents" className="flex items-center gap-2.5 rounded-md px-2 py-1 font-semibold text-fg">
      <span className="grid size-7 place-items-center rounded-md bg-ok-bg ring-1 ring-inset ring-ok/30">
        <RotateCcw className="size-4 text-ok" aria-hidden />
      </span>
      <span className="text-[0.9375rem] tracking-tight">Rollback Referee</span>
    </Link>
  )
}

function initials(email: string): string {
  const name = email.split('@')[0] ?? ''
  const parts = name.split(/[._-]+/).filter(Boolean)
  return ((parts[0]?.[0] ?? '') + (parts[1]?.[0] ?? parts[0]?.[1] ?? '')).toUpperCase() || '?'
}

function SidebarBody({ onNavigate }: { onNavigate?: () => void }) {
  const { me, signOut } = useAuth()
  return (
    <div className="flex h-full flex-col gap-6 p-3">
      <Brand />
      <nav aria-label="Primary" className="flex-1">
        <ul className="space-y-0.5">
          {NAV.map(({ to, label, Icon }) => (
            <li key={to}>
              <NavLink
                to={to}
                onClick={onNavigate}
                className={({ isActive }) =>
                  cx(
                    'flex min-h-9 items-center gap-2.5 rounded-md px-2.5 text-sm transition-colors',
                    isActive
                      ? 'bg-raised font-medium text-fg ring-1 ring-inset ring-line'
                      : 'text-muted hover:bg-raised/60 hover:text-fg',
                  )
                }
              >
                <Icon className="size-4" aria-hidden />
                {label}
              </NavLink>
            </li>
          ))}
        </ul>
      </nav>
      <div className="space-y-3 border-t border-line pt-3">
        <ThemeSwitch />
        {me && (
          <div className="flex items-center gap-2.5 px-1">
            <span
              aria-hidden
              className="grid size-8 shrink-0 place-items-center rounded-full bg-info-bg text-xs font-semibold text-info ring-1 ring-inset ring-info/30"
            >
              {initials(me.email)}
            </span>
            <div className="min-w-0 flex-1">
              <div className="truncate text-sm text-fg" title={me.email}>
                {me.email}
              </div>
              <Badge tone={me.role === 'viewer' ? 'neutral' : 'info'} className="mt-0.5">
                {me.role}
              </Badge>
            </div>
            <Button variant="ghost" onClick={() => void signOut()} aria-label="Sign out" title="Sign out">
              <LogOut className="size-4" aria-hidden />
            </Button>
          </div>
        )}
      </div>
    </div>
  )
}

function Crumbs() {
  const { pathname } = useLocation()
  const [, section, id] = pathname.split('/')
  const page = NAV.find((n) => n.to === `/${section}`)
  return (
    <nav aria-label="Breadcrumb" className="min-w-0">
      <ol className="flex items-center gap-1.5 text-sm">
        <li className={cx('truncate', id ? 'text-muted' : 'font-medium text-fg')}>
          {id && page ? <Link to={page.to} className="hover:text-fg">{page.label}</Link> : page?.label}
        </li>
        {id && (
          <li className="flex min-w-0 items-center gap-1.5 font-mono text-[0.8125rem] font-medium text-fg" aria-current="page">
            <ChevronRight className="size-3.5 shrink-0 text-faint" aria-hidden />
            <span className="truncate">{id.slice(0, 8)}</span>
          </li>
        )}
      </ol>
    </nav>
  )
}

export function Layout() {
  const fetching = useIsFetching() > 0
  const { pathname } = useLocation()
  const drawer = useRef<HTMLDialogElement>(null)
  const [palette, setPalette] = useState(false)
  const openPalette = useCallback(() => {
    drawer.current?.close()
    setPalette(true)
  }, [])
  usePaletteShortcut(openPalette)

  // Close the mobile drawer whenever the route changes.
  useEffect(() => drawer.current?.close(), [pathname])

  return (
    <div className="min-h-screen lg:grid lg:grid-cols-[15rem_1fr]">
      <a
        href="#main"
        className="sr-only focus:not-sr-only focus:absolute focus:left-2 focus:top-2 focus:z-50 focus:rounded focus:bg-raised focus:px-3 focus:py-2"
      >
        Skip to content
      </a>
      <aside className="sticky top-0 hidden h-screen border-r border-line bg-surface lg:block">
        <SidebarBody />
      </aside>

      <dialog
        ref={drawer}
        aria-label="Navigation"
        className="m-0 h-dvh max-h-dvh w-72 max-w-[85vw] border-r border-line bg-surface p-0 text-fg backdrop:bg-black/50 lg:hidden"
        onClick={(e) => e.target === drawer.current && drawer.current?.close()}
      >
        <div className="absolute right-2 top-2">
          <Button variant="ghost" aria-label="Close navigation" onClick={() => drawer.current?.close()}>
            <X className="size-4" aria-hidden />
          </Button>
        </div>
        <SidebarBody onNavigate={() => drawer.current?.close()} />
      </dialog>

      <div className="min-w-0">
        <header className="sticky top-0 z-30 border-b border-line bg-canvas/85 backdrop-blur">
          <div className="mx-auto flex h-14 max-w-7xl items-center gap-3 px-4 sm:px-6">
            <Button
              variant="ghost"
              className="-ml-2 lg:hidden"
              aria-label="Open navigation"
              onClick={() => drawer.current?.showModal()}
            >
              <Menu className="size-5" aria-hidden />
            </Button>
            <Crumbs />
            <button
              type="button"
              onClick={openPalette}
              aria-keyshortcuts="Meta+K Control+K"
              className="ml-auto inline-flex min-h-9 cursor-pointer items-center gap-2 rounded-md border border-line bg-surface px-2.5 text-sm text-faint transition-colors hover:border-line-strong hover:text-fg"
            >
              <Search className="size-4" aria-hidden />
              <span className="hidden md:inline">Search…</span>
              <span className="sr-only md:hidden">Search</span>
              <kbd className="hidden rounded border border-line px-1 font-mono text-[0.6875rem] md:inline">⌘K</kbd>
            </button>
            <span
              className="flex items-center gap-2 text-xs text-faint"
              role="status"
              aria-label={fetching ? 'Refreshing' : 'Up to date'}
            >
              <span
                aria-hidden
                className={cx(
                  'size-2 rounded-full transition-colors',
                  fetching ? 'animate-pulse bg-info' : 'bg-ok',
                )}
              />
              <span className="hidden sm:inline">{fetching ? 'Refreshing' : 'Auto-refresh on'}</span>
            </span>
          </div>
        </header>
        <ApprovalBanner />
        <CommandPalette open={palette} onClose={() => setPalette(false)} />
        <main id="main" className="mx-auto max-w-7xl px-4 py-6 sm:px-6">
          {/* keyed by path, so navigating away from a broken screen clears the error */}
          <ErrorBoundary key={pathname}>
            <Outlet />
          </ErrorBoundary>
        </main>
      </div>
    </div>
  )
}
