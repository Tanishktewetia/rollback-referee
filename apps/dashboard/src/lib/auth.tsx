import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useCallback, useEffect, useMemo, useState, type ReactNode } from 'react'
import { api, configureApi } from './api'
import { AuthContext, DEV_TOKEN_KEY, authMode, supabase, type Auth } from './session'

export function AuthProvider({ children }: { children: ReactNode }) {
  const client = useQueryClient()
  const [devToken, setDevToken] = useState<string | null>(() =>
    sessionStorage.getItem(DEV_TOKEN_KEY),
  )
  const [supabaseToken, setSupabaseToken] = useState<string | null>(null)
  const [ready, setReady] = useState(authMode === 'dev')

  useEffect(() => {
    if (!supabase) return
    supabase.auth.getSession().then(({ data }) => {
      setSupabaseToken(data.session?.access_token ?? null)
      setReady(true)
    })
    const { data } = supabase.auth.onAuthStateChange((_event, session) =>
      setSupabaseToken(session?.access_token ?? null),
    )
    return () => data.subscription.unsubscribe()
  }, [])

  const token = authMode === 'dev' ? devToken : supabaseToken

  const clear = useCallback(() => {
    sessionStorage.removeItem(DEV_TOKEN_KEY)
    setDevToken(null)
    setSupabaseToken(null)
    client.clear()
  }, [client])

  useEffect(() => {
    configureApi(async () => {
      if (supabase) return (await supabase.auth.getSession()).data.session?.access_token ?? null
      return sessionStorage.getItem(DEV_TOKEN_KEY)
    }, clear)
  }, [clear])

  const meQuery = useQuery({
    queryKey: ['me', token],
    queryFn: api.me,
    enabled: Boolean(token),
    retry: false,
    staleTime: 60_000,
  })

  const value = useMemo<Auth>(
    () => ({
      me: meQuery.data,
      loading: !ready || (Boolean(token) && meQuery.isPending),
      signedIn: Boolean(token) && meQuery.isSuccess,
      canDecide: meQuery.data?.role === 'operator' || meQuery.data?.role === 'admin',
      error: meQuery.error,
      signInDev: async (email, role) => {
        const out = await api.devSession(email, role)
        sessionStorage.setItem(DEV_TOKEN_KEY, out.token)
        setDevToken(out.token)
      },
      signInGoogle: async () => {
        await supabase?.auth.signInWithOAuth({
          provider: 'google',
          options: { redirectTo: window.location.origin },
        })
      },
      signOut: async () => {
        await supabase?.auth.signOut()
        clear()
      },
    }),
    [meQuery.data, meQuery.isPending, meQuery.isSuccess, meQuery.error, ready, token, clear],
  )
  return <AuthContext value={value}>{children}</AuthContext>
}
