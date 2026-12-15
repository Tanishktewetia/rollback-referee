import { useIsFetching } from '@tanstack/react-query'
import { LogOut, RotateCcw } from 'lucide-react'
import { Link, NavLink, Outlet, useLocation } from 'react-router'
import { ErrorBoundary } from './ErrorBoundary'
import { useAuth } from '../lib/session'
import { Badge, Button } from './ui'
import { cx } from '../lib/cx'

export function Layout() {
  const { me, signOut } = useAuth()
  const fetching = useIsFetching() > 0
  const { pathname } = useLocation()
  return (
    <div className="min-h-screen">
      <a
        href="#main"
        className="sr-only focus:not-sr-only focus:absolute focus:left-2 focus:top-2 focus:z-50 focus:rounded focus:bg-raised focus:px-3 focus:py-2"
      >
        Skip to content
      </a>
      <header className="sticky top-0 z-30 border-b border-line bg-canvas/90 backdrop-blur">
        <div className="mx-auto flex h-14 max-w-7xl items-center gap-6 px-4 sm:px-6">
          <Link to="/incidents" className="flex items-center gap-2 font-semibold text-fg">
            <RotateCcw className="size-5 text-ok" aria-hidden />
            <span>Rollback Referee</span>
          </Link>
          <nav aria-label="Primary" className="flex items-center gap-1">
            <NavLink
              to="/incidents"
              className={({ isActive }) =>
                cx(
                  'rounded-md px-2.5 py-1.5 text-sm transition-colors',
                  isActive ? 'bg-raised text-fg' : 'text-muted hover:text-fg',
                )
              }
            >
              Incidents
            </NavLink>
          </nav>
          <div className="ml-auto flex items-center gap-3">
            <span
              className={cx(
                'size-2 rounded-full transition-colors',
                fetching ? 'bg-info' : 'bg-line-strong',
              )}
              role="status"
              aria-label={fetching ? 'Refreshing' : 'Up to date'}
              title={fetching ? 'Refreshing' : 'Up to date'}
            />
            {me && (
              <span className="hidden items-center gap-2 text-sm text-muted sm:flex">
                <span className="max-w-48 truncate">{me.email}</span>
                <Badge tone={me.role === 'viewer' ? 'neutral' : 'info'}>{me.role}</Badge>
              </span>
            )}
            <Button variant="ghost" onClick={() => void signOut()} aria-label="Sign out">
              <LogOut className="size-4" aria-hidden />
            </Button>
          </div>
        </div>
      </header>
      <main id="main" className="mx-auto max-w-7xl px-4 py-6 sm:px-6">
        {/* keyed by path, so navigating away from a broken screen clears the error */}
        <ErrorBoundary key={pathname}>
          <Outlet />
        </ErrorBoundary>
      </main>
    </div>
  )
}
