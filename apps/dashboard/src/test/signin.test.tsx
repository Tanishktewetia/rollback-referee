import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import { ApiError } from '../lib/api'
import { AuthContext, type Auth } from '../lib/session'
import { oauthError } from '../lib/oauth'
import { SignInScreen } from '../screens/SignIn'

function renderSignIn(overrides: Partial<Auth> = {}) {
  const auth: Auth = {
    me: undefined,
    loading: false,
    signedIn: false,
    canDecide: false,
    signInDev: vi.fn(async () => {}),
    signInGoogle: vi.fn(async () => {}),
    signOut: vi.fn(async () => {}),
    error: null,
    ...overrides,
  }
  render(
    <AuthContext value={auth}>
      <SignInScreen />
    </AuthContext>,
  )
  return auth
}

describe('sign-in page', () => {
  it('reads the reason Supabase puts in the URL after a failed Google sign-in', () => {
    expect(oauthError('#error=access_denied&error_description=Signups+not+allowed', '')).toBe(
      'Signups not allowed',
    )
    expect(oauthError('', '?error=server_error')).toBe('server_error')
    expect(oauthError('#access_token=abc', '')).toBeNull()
  })

  it('signs in locally with the chosen email and role', async () => {
    const auth = renderSignIn()
    const email = screen.getByLabelText('Email')
    await userEvent.clear(email)
    await userEvent.type(email, 'oncall@example.com')
    await userEvent.click(screen.getByRole('radio', { name: /viewer/ }))
    await userEvent.click(screen.getByRole('button', { name: /sign in/i }))
    expect(auth.signInDev).toHaveBeenCalledWith('oncall@example.com', 'viewer')
  })

  it('tells a signed-in account without a role what to do and lets it sign out', async () => {
    const auth = renderSignIn({ error: new ApiError(403, 'not a registered operator') })
    expect(screen.getByRole('alert')).toHaveTextContent('this account has no role yet')
    expect(screen.queryByLabelText('Email')).toBeNull()
    await userEvent.click(screen.getByRole('button', { name: 'Use a different account' }))
    expect(auth.signOut).toHaveBeenCalled()
  })

  it('shows a failed sign-in next to the form', async () => {
    renderSignIn({
      signInDev: vi.fn(async () => {
        throw new ApiError(404, 'Not Found')
      }),
    })
    await userEvent.click(screen.getByRole('button', { name: /sign in/i }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Not Found')
  })
})
