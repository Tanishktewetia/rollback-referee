/** Supabase sends a failed OAuth round trip back with the reason in the URL fragment. */
export function oauthError(hash: string, search: string): string | null {
  for (const raw of [hash.replace(/^#/, ''), search.replace(/^\?/, '')]) {
    const p = new URLSearchParams(raw)
    const err = p.get('error_description') ?? p.get('error')
    if (err) return err.replace(/\+/g, ' ')
  }
  return null
}
