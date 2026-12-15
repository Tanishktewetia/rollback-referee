import { RotateCcw } from 'lucide-react'
import { useState, type FormEvent } from 'react'
import { ErrorNote, Button } from '../components/ui'
import { authMode, useAuth } from '../lib/session'

export function SignInScreen() {
  const { signInDev, signInGoogle, error: meError } = useAuth()
  const [email, setEmail] = useState('dev-operator@example.com')
  const [role, setRole] = useState<'viewer' | 'operator'>('operator')
  const [error, setError] = useState<unknown>(null)
  const [busy, setBusy] = useState(false)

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

  return (
    <main className="flex min-h-screen items-center justify-center p-4">
      <div className="w-full max-w-sm rounded-lg border border-line bg-surface p-6">
        <div className="mb-6 flex items-center gap-2">
          <RotateCcw className="size-6 text-ok" aria-hidden />
          <h1 className="text-lg font-semibold">Rollback Referee</h1>
        </div>
        <p className="mb-5 text-sm text-muted">
          Evidence-backed rollback decisions for Cloud Run. Operators approve; nothing changes
          traffic on its own.
        </p>
        {(error || meError) && (
          <div className="mb-4">
            <ErrorNote error={error ?? meError} />
          </div>
        )}
        {authMode === 'supabase' ? (
          <Button variant="primary" className="w-full" onClick={() => void signInGoogle()}>
            Sign in with Google
          </Button>
        ) : (
          <form onSubmit={submit} className="space-y-4">
            <div>
              <label htmlFor="email" className="mb-1 block text-sm text-muted">
                Email
              </label>
              <input
                id="email"
                type="email"
                required
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                className="w-full rounded-md border border-line-strong bg-canvas px-3 py-2 text-sm text-fg"
              />
            </div>
            <fieldset>
              <legend className="mb-1 text-sm text-muted">Role</legend>
              <div className="flex gap-2">
                {(['operator', 'viewer'] as const).map((r) => (
                  <label
                    key={r}
                    className="flex flex-1 cursor-pointer items-center gap-2 rounded-md border border-line-strong px-3 py-2 text-sm has-checked:border-info has-checked:bg-info-bg"
                  >
                    <input
                      type="radio"
                      name="role"
                      value={r}
                      checked={role === r}
                      onChange={() => setRole(r)}
                      className="accent-info"
                    />
                    {r}
                  </label>
                ))}
              </div>
            </fieldset>
            <Button type="submit" variant="primary" className="w-full" disabled={busy}>
              {busy ? 'Signing in…' : 'Sign in (local development)'}
            </Button>
            <p className="text-xs text-faint">
              Dev sign-in exists only when the API runs with AUTH_MODE=dev locally. Staging and
              production use Google sign-in through Supabase.
            </p>
          </form>
        )}
      </div>
    </main>
  )
}
