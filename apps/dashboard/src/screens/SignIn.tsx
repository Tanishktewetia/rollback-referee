import { CircleCheck, FileSearch, RotateCcw, ShieldCheck, UserCheck } from 'lucide-react'
import { useState, type FormEvent, type ReactNode } from 'react'
import { ThemeSwitch } from '../components/ThemeSwitch'
import { Button, ErrorNote } from '../components/ui'
import { ApiError } from '../lib/api'
import { oauthError } from '../lib/oauth'
import { authMode, useAuth } from '../lib/session'

const STEPS: { Icon: typeof FileSearch; title: string; text: string }[] = [
  {
    Icon: FileSearch,
    title: 'Investigates every alert',
    text: 'Reads metrics, logs and revision history, and cites the evidence behind each claim.',
  },
  {
    Icon: UserCheck,
    title: 'You approve the rollback',
    text: 'Policy checks the proposal first. Nothing changes traffic until an operator approves.',
  },
  {
    Icon: CircleCheck,
    title: 'Recovery is verified',
    text: 'Clean minutes are read twice and probes must pass before an incident is resolved.',
  },
]

function GoogleMark() {
  return (
    <svg viewBox="0 0 48 48" className="size-4.5" aria-hidden>
      <path fill="#FFC107" d="M43.6 20.5H42V20H24v8h11.3C33.7 32.7 29.2 36 24 36c-6.6 0-12-5.4-12-12s5.4-12 12-12c3.1 0 5.8 1.2 7.9 3.1l5.7-5.7C34 6.1 29.3 4 24 4 12.9 4 4 12.9 4 24s8.9 20 20 20 20-8.9 20-20c0-1.3-.1-2.4-.4-3.5z" />
      <path fill="#FF3D00" d="m6.3 14.7 6.6 4.8C14.7 15.1 19 12 24 12c3.1 0 5.8 1.2 7.9 3.1l5.7-5.7C34 6.1 29.3 4 24 4 16.3 4 9.7 8.3 6.3 14.7z" />
      <path fill="#4CAF50" d="M24 44c5.2 0 9.9-2 13.4-5.2l-6.2-5.2C29.2 35.1 26.7 36 24 36c-5.2 0-9.6-3.3-11.3-8l-6.5 5C9.5 39.6 16.2 44 24 44z" />
      <path fill="#1976D2" d="M43.6 20.5H42V20H24v8h11.3c-.8 2.2-2.2 4.2-4.1 5.6l6.2 5.2C37 39.2 44 34 44 24c0-1.3-.1-2.4-.4-3.5z" />
    </svg>
  )
}

function Panel({ children }: { children: ReactNode }) {
  return (
    <div className="w-full max-w-sm rounded-xl border border-line bg-surface p-6 shadow-(--shadow-pop) sm:p-8">
      {children}
    </div>
  )
}

export function SignInScreen() {
  const { signInDev, signInGoogle, signOut, error: meError } = useAuth()
  const [email, setEmail] = useState('dev-operator@example.com')
  const [role, setRole] = useState<'viewer' | 'operator'>('operator')
  const [error, setError] = useState<unknown>(null)
  const [busy, setBusy] = useState(false)
  const redirectError = oauthError(window.location.hash, window.location.search)
  // Signed in with Google, but no operator row: say so, and offer a way out.
  const noRole = meError instanceof ApiError && meError.status === 403

  async function submit(e: FormEvent) {
    e.preventDefault()
    setBusy(true)
    setError(null)
    try {
      await signInDev(email, role)
    } catch (err) {
      setError(err)
    } finally {
      setBusy(false)
    }
  }

  async function google() {
    setBusy(true)
    setError(null)
    try {
      await signInGoogle()
    } catch (err) {
      setError(err)
      setBusy(false)
    }
  }

  return (
    <div className="grid min-h-screen lg:grid-cols-[1.1fr_1fr]">
      <section
        aria-label="About Rollback Referee"
        className="relative hidden overflow-hidden border-r border-line bg-surface lg:flex lg:flex-col lg:justify-between lg:p-12"
      >
        <div
          aria-hidden
          className="pointer-events-none absolute inset-0 opacity-[0.35] [background-image:linear-gradient(var(--color-line)_1px,transparent_1px),linear-gradient(90deg,var(--color-line)_1px,transparent_1px)] [background-size:32px_32px] [mask-image:radial-gradient(ellipse_at_top_left,black,transparent_70%)]"
        />
        <div className="relative flex items-center gap-2.5 font-semibold">
          <span className="grid size-8 place-items-center rounded-md bg-ok-bg ring-1 ring-inset ring-ok/30">
            <RotateCcw className="size-4.5 text-ok" aria-hidden />
          </span>
          Rollback Referee
        </div>
        <div className="relative max-w-lg space-y-8">
          <div className="space-y-3">
            <p className="text-3xl font-semibold tracking-tight text-balance">
              Evidence-backed rollback decisions for Cloud Run.
            </p>
            <p className="text-muted text-pretty">
              When a deploy breaks production, the referee works out whether rolling back will
              help, shows its evidence, and waits for your call.
            </p>
          </div>
          <ol className="space-y-5">
            {STEPS.map(({ Icon, title, text }, i) => (
              <li key={title} className="flex gap-4">
                <span className="grid size-9 shrink-0 place-items-center rounded-lg bg-raised ring-1 ring-inset ring-line">
                  <Icon className="size-4.5 text-info" aria-hidden />
                </span>
                <div>
                  <div className="text-sm font-medium">
                    <span className="sr-only">Step {i + 1}: </span>
                    {title}
                  </div>
                  <p className="text-sm text-muted">{text}</p>
                </div>
              </li>
            ))}
          </ol>
        </div>
        <p className="relative flex items-center gap-2 text-xs text-faint">
          <ShieldCheck className="size-3.5" aria-hidden />
          Every decision and traffic change is written to an audit trail.
        </p>
      </section>

      <main className="flex flex-col items-center justify-center gap-6 p-4 sm:p-8">
        <Panel>
          <div className="mb-6 flex items-center gap-2.5 lg:hidden">
            <span className="grid size-8 place-items-center rounded-md bg-ok-bg ring-1 ring-inset ring-ok/30">
              <RotateCcw className="size-4.5 text-ok" aria-hidden />
            </span>
            <span className="font-semibold">Rollback Referee</span>
          </div>
          <h1 className="text-xl font-semibold tracking-tight">Sign in</h1>
          <p className="mb-6 mt-1 text-sm text-muted">
            {authMode === 'supabase'
              ? 'Use the Google account your team registered as an operator or viewer.'
              : 'Local development: pick an email and a role.'}
          </p>

          {noRole ? (
            <div className="space-y-4">
              <div role="alert" className="rounded-md border border-warn/40 bg-warn-bg px-3 py-2.5 text-sm text-warn">
                You are signed in, but this account has no role yet. Ask an admin to add you as a
                viewer or operator, then sign in again.
              </div>
              <Button className="w-full" onClick={() => void signOut()}>
                Use a different account
              </Button>
            </div>
          ) : (
            <>
              {(error || meError || redirectError) && (
                <div className="mb-4">
                  <ErrorNote error={error ?? meError ?? redirectError} />
                </div>
              )}
              {authMode === 'supabase' ? (
                <Button className="w-full min-h-11" onClick={() => void google()} disabled={busy}>
                  <GoogleMark />
                  {busy ? 'Redirecting to Google…' : 'Sign in with Google'}
                </Button>
              ) : (
                <form onSubmit={submit} className="space-y-4">
                  <div>
                    <label htmlFor="email" className="mb-1.5 block text-sm font-medium">
                      Email
                    </label>
                    <input
                      id="email"
                      type="email"
                      required
                      autoComplete="email"
                      value={email}
                      onChange={(e) => setEmail(e.target.value)}
                      className="w-full min-h-10 rounded-md border border-line-strong bg-canvas px-3 text-sm text-fg transition-colors focus:border-info focus:outline-none"
                    />
                  </div>
                  <fieldset>
                    <legend className="mb-1.5 text-sm font-medium">Role</legend>
                    <div className="grid grid-cols-2 gap-2">
                      {(['operator', 'viewer'] as const).map((r) => (
                        <label
                          key={r}
                          className="flex min-h-10 cursor-pointer items-center gap-2 rounded-md border border-line-strong px-3 text-sm transition-colors has-checked:border-info has-checked:bg-info-bg has-focus-visible:outline-2 has-focus-visible:outline-info"
                        >
                          <input
                            type="radio"
                            name="role"
                            value={r}
                            checked={role === r}
                            onChange={() => setRole(r)}
                            className="accent-info"
                          />
                          <span>
                            {r}
                            <span className="block text-xs text-faint">
                              {r === 'operator' ? 'can approve' : 'read only'}
                            </span>
                          </span>
                        </label>
                      ))}
                    </div>
                  </fieldset>
                  <Button type="submit" variant="primary" className="w-full min-h-10" disabled={busy}>
                    {busy ? 'Signing in…' : 'Sign in (local development)'}
                  </Button>
                  <p className="text-xs text-faint">
                    Dev sign-in exists only when the API runs with AUTH_MODE=dev locally. Staging and
                    production use Google sign-in through Supabase.
                  </p>
                </form>
              )}
            </>
          )}
        </Panel>
        <ThemeSwitch className="w-full max-w-60" />
      </main>
    </div>
  )
}
