import { Bell, BellOff, LogOut } from 'lucide-react'
import { useState, type ReactNode } from 'react'
import { ThemeSwitch } from '../components/ThemeSwitch'
import { Badge, Button, Mono } from '../components/ui'
import { disableNotifications, enableNotifications, useNotifyState } from '../lib/alerts'
import { authMode, useAuth } from '../lib/session'

const ROLE_CAN: Record<string, string> = {
  viewer: 'Can read incidents, evidence, the audit log and reports. Cannot approve or reject.',
  operator: 'Can do everything a viewer can, approve or reject a rollback, and re-run an investigation.',
  admin: 'Operator rights. Roles are assigned in the operators table, not here.',
}

function Section({ title, description, children }: { title: string; description: string; children: ReactNode }) {
  return (
    <section className="grid gap-4 border-b border-line py-6 last:border-0 md:grid-cols-[16rem_1fr]">
      <div>
        <h2 className="text-sm font-semibold">{title}</h2>
        <p className="mt-1 text-sm text-muted">{description}</p>
      </div>
      <div className="min-w-0">{children}</div>
    </section>
  )
}

export function SettingsScreen() {
  const { me, signOut } = useAuth()
  const notify = useNotifyState()
  const [asking, setAsking] = useState(false)

  return (
    <div className="max-w-4xl">
      <h1 className="text-xl font-semibold tracking-tight">Settings</h1>
      <p className="text-sm text-muted">Saved in this browser, except your role.</p>

      <Section title="Profile" description="Who the API thinks you are. Your role comes from the operators table.">
        <dl className="grid gap-3 text-sm sm:grid-cols-2">
          <div className="min-w-0">
            <dt className="text-xs text-faint">Email</dt>
            <dd className="truncate">{me?.email}</dd>
          </div>
          <div>
            <dt className="text-xs text-faint">Role</dt>
            <dd>{me && <Badge tone={me.role === 'viewer' ? 'neutral' : 'info'}>{me.role}</Badge>}</dd>
          </div>
          <div className="min-w-0 sm:col-span-2">
            <dt className="text-xs text-faint">Subject</dt>
            <dd className="truncate">
              <Mono>{me?.subject}</Mono>
            </dd>
          </div>
          {me && <dd className="text-muted sm:col-span-2">{ROLE_CAN[me.role]}</dd>}
        </dl>
      </Section>

      <Section title="Appearance" description="System follows your operating system's light or dark setting.">
        <ThemeSwitch className="max-w-xs" />
      </Section>

      <Section
        title="Notifications"
        description="A browser notification when a rollback starts waiting for a decision while this tab is in the background."
      >
        <div className="space-y-3 text-sm">
          <p role="status">
            {notify === 'on' && 'On in this browser.'}
            {notify === 'off' && 'Off.'}
            {notify === 'blocked' && 'Blocked in this browser’s site settings. Allow notifications there first.'}
            {notify === 'unsupported' && 'This browser does not support notifications.'}
          </p>
          {notify === 'on' ? (
            <Button onClick={disableNotifications}>
              <BellOff className="size-4" aria-hidden />
              Turn off
            </Button>
          ) : (
            <Button
              disabled={notify === 'blocked' || notify === 'unsupported' || asking}
              onClick={() => {
                setAsking(true)
                void enableNotifications().finally(() => setAsking(false))
              }}
            >
              <Bell className="size-4" aria-hidden />
              {asking ? 'Waiting for the browser…' : 'Turn on'}
            </Button>
          )}
          <p className="text-xs text-faint">
            The banner under the header shows waiting rollbacks on every page either way.
          </p>
        </div>
      </Section>

      <Section
        title="Session"
        description={
          authMode === 'supabase'
            ? 'Signed in with Google through Supabase.'
            : 'Local development session with a dev token.'
        }
      >
        <Button variant="danger" onClick={() => void signOut()}>
          <LogOut className="size-4" aria-hidden />
          Sign out
        </Button>
      </Section>
    </div>
  )
}
