import { createClient, type SupabaseClient } from '@supabase/supabase-js'
import { createContext, use } from 'react'
import type { Me } from './types'

// Two ways in. With VITE_SUPABASE_URL set (staging, production) operators sign in with
// Google through Supabase and the API verifies Supabase's JWT. Without it (local
// development) the API's dev-only /v1/dev/session route issues a short-lived token.
const SUPABASE_URL = import.meta.env.VITE_SUPABASE_URL as string | undefined
const SUPABASE_KEY = import.meta.env.VITE_SUPABASE_ANON_KEY as string | undefined
export const authMode: 'supabase' | 'dev' = SUPABASE_URL && SUPABASE_KEY ? 'supabase' : 'dev'
export const supabase: SupabaseClient | null =
  authMode === 'supabase' ? createClient(SUPABASE_URL!, SUPABASE_KEY!) : null

export const DEV_TOKEN_KEY = 'rr.devToken'

export interface Auth {
  me: Me | undefined
  loading: boolean
  signedIn: boolean
  canDecide: boolean
  signInDev: (email: string, role: 'viewer' | 'operator') => Promise<void>
  signInGoogle: () => Promise<void>
  signOut: () => Promise<void>
  error: Error | null
}

export const AuthContext = createContext<Auth | null>(null)

export function useAuth(): Auth {
  const ctx = use(AuthContext)
  if (!ctx) throw new Error('useAuth outside AuthProvider')
  return ctx
}
