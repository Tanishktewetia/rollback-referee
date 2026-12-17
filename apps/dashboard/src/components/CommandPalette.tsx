import { useQuery } from '@tanstack/react-query'
import {
  Boxes,
  CornerDownLeft,
  LayoutDashboard,
  LogOut,
  Monitor,
  Moon,
  ScrollText,
  Search,
  Settings,
  Siren,
  Sun,
  type LucideIcon,
} from 'lucide-react'
import { useEffect, useId, useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router'
import { api } from '../lib/api'
import { cx } from '../lib/cx'
import { ago, humanize } from '../lib/format'
import { useDebounced } from '../lib/hooks'
import { useAuth } from '../lib/session'
import { setPreference } from '../lib/theme'

interface Command {
  id: string
  group: 'Go to' | 'Incidents' | 'Preferences'
  label: string
  hint?: string
  Icon: LucideIcon
  run: () => void
}

/** Cmd+K (Ctrl+K elsewhere) from anywhere, or the search button in the header. */
export function CommandPalette({ open, onClose }: { open: boolean; onClose: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null)
  const input = useRef<HTMLInputElement>(null)
  const navigate = useNavigate()
  const { signOut } = useAuth()
  const [text, setText] = useState('')
  const [active, setActive] = useState(0)
  const q = useDebounced(text.trim(), 200)
  const listId = useId()

  useEffect(() => {
    const d = dialog.current
    if (!d) return
    if (open && !d.open) {
      d.showModal()
      input.current?.focus()
    } else if (!open && d.open) d.close()
  }, [open])

  const incidents = useQuery({
    queryKey: ['palette', q],
    queryFn: () => api.incidents({ q, limit: 6 }),
    enabled: open && q.length > 0,
    staleTime: 10_000,
  })

  const commands = useMemo<Command[]>(() => {
    const go = (to: string) => () => void navigate(to)
    const all: Command[] = [
      { id: 'overview', group: 'Go to', label: 'Overview', Icon: LayoutDashboard, run: go('/overview') },
      { id: 'incidents', group: 'Go to', label: 'Incidents', Icon: Siren, run: go('/incidents') },
      { id: 'approval', group: 'Go to', label: 'Incidents needing approval', Icon: Siren, run: go('/incidents?filter=approval') },
      { id: 'services', group: 'Go to', label: 'Services', Icon: Boxes, run: go('/services') },
      { id: 'audit', group: 'Go to', label: 'Audit log', Icon: ScrollText, run: go('/audit') },
      { id: 'settings', group: 'Go to', label: 'Settings', Icon: Settings, run: go('/settings') },
      { id: 'light', group: 'Preferences', label: 'Theme: light', Icon: Sun, run: () => setPreference('light') },
      { id: 'dark', group: 'Preferences', label: 'Theme: dark', Icon: Moon, run: () => setPreference('dark') },
      { id: 'system', group: 'Preferences', label: 'Theme: follow the system', Icon: Monitor, run: () => setPreference('system') },
      { id: 'signout', group: 'Preferences', label: 'Sign out', Icon: LogOut, run: () => void signOut() },
    ]
    const needle = text.trim().toLowerCase()
    const matched = needle ? all.filter((c) => c.label.toLowerCase().includes(needle)) : all
    const found: Command[] = (incidents.data?.items ?? []).map((i) => ({
      id: `incident-${i.id}`,
      group: 'Incidents',
      label: `${i.service} · ${humanize(i.symptom)}`,
      hint: `${humanize(i.state.toLowerCase())} · ${ago(i.opened_at)} · ${i.id.slice(0, 8)}`,
      Icon: Siren,
      run: go(`/incidents/${i.id}`),
    }))
    return [...matched.filter((c) => c.group === 'Go to'), ...found, ...matched.filter((c) => c.group === 'Preferences')]
  }, [text, incidents.data, navigate, signOut])

  const current = Math.min(active, Math.max(commands.length - 1, 0))

  // Every way out (Esc, backdrop, a command) comes through here, so it opens fresh.
  function close() {
    setText('')
    setActive(0)
    onClose()
  }

  function run(c: Command | undefined) {
    if (!c) return
    close()
    c.run()
  }

  function onKeyDown(e: React.KeyboardEvent) {
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault()
      const step = e.key === 'ArrowDown' ? 1 : -1
      setActive((current + step + commands.length) % Math.max(commands.length, 1))
    } else if (e.key === 'Enter') {
      e.preventDefault()
      run(commands[current])
    }
  }

  useEffect(() => {
    document.getElementById(`${listId}-${current}`)?.scrollIntoView({ block: 'nearest' })
  }, [current, listId])

  let lastGroup = ''
  return (
    <dialog
      ref={dialog}
      aria-label="Command palette"
      onClose={close}
      onClick={(e) => e.target === dialog.current && close()}
      className="mx-auto mt-[12vh] w-[min(36rem,calc(100vw-2rem))] rounded-xl border border-line bg-surface p-0 text-fg shadow-(--shadow-pop) backdrop:bg-black/50"
    >
      <div className="flex items-center gap-2 border-b border-line px-3">
        <Search className="size-4 shrink-0 text-faint" aria-hidden />
        <input
          ref={input}
          role="combobox"
          aria-expanded="true"
          aria-controls={listId}
          aria-activedescendant={commands.length ? `${listId}-${current}` : undefined}
          aria-label="Search pages, incidents and settings"
          placeholder="Search pages, incidents and settings…"
          value={text}
          maxLength={100}
          onChange={(e) => {
            setText(e.target.value)
            setActive(0)
          }}
          onKeyDown={onKeyDown}
          className="h-12 min-w-0 flex-1 bg-transparent text-sm placeholder:text-faint focus:outline-none focus-visible:outline-none"
        />
        <kbd className="rounded border border-line px-1.5 font-mono text-[0.6875rem] text-faint">esc</kbd>
      </div>
      <ul id={listId} role="listbox" aria-label="Results" className="max-h-[50vh] overflow-y-auto p-1.5">
        {commands.map((c, i) => {
          const header = c.group !== lastGroup
          lastGroup = c.group
          return (
            <li key={c.id} role="presentation">
              {header && (
                <div role="presentation" className="px-2.5 pb-1 pt-2 text-[0.6875rem] font-medium uppercase tracking-wide text-faint">
                  {c.group}
                </div>
              )}
              <div
                id={`${listId}-${i}`}
                role="option"
                aria-selected={i === current}
                onMouseMove={() => setActive(i)}
                onClick={() => run(c)}
                className={cx(
                  'flex cursor-pointer items-center gap-2.5 rounded-md px-2.5 py-2 text-sm',
                  i === current ? 'bg-raised text-fg' : 'text-muted',
                )}
              >
                <c.Icon className="size-4 shrink-0" aria-hidden />
                <span className="min-w-0 flex-1 truncate">
                  {c.label}
                  {c.hint && <span className="block truncate text-xs text-faint">{c.hint}</span>}
                </span>
                {i === current && <CornerDownLeft className="size-3.5 text-faint" aria-hidden />}
              </div>
            </li>
          )
        })}
        {commands.length === 0 && (
          <li className="px-3 py-6 text-center text-sm text-muted">
            {incidents.isFetching ? 'Searching incidents…' : `Nothing matches “${text.trim()}”.`}
          </li>
        )}
      </ul>
    </dialog>
  )
}
