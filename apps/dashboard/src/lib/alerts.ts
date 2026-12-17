// Approval alerts: the banner on every page and the opt-in browser notification.
// A proposal expires in minutes, so the operator must hear about it wherever they are.

import { useQuery } from '@tanstack/react-query'
import { useEffect, useRef, useSyncExternalStore } from 'react'
import { useNavigate } from 'react-router'
import { api } from './api'
import { utc } from './format'
import type { PendingApproval } from './types'

export const NOTIFY_KEY = 'rr.notify'
const listeners = new Set<() => void>()
const changed = () => listeners.forEach((l) => l())

export type NotifyState = 'unsupported' | 'blocked' | 'on' | 'off'

export function notifyState(): NotifyState {
  if (typeof Notification === 'undefined') return 'unsupported'
  if (Notification.permission === 'denied') return 'blocked'
  return Notification.permission === 'granted' && localStorage.getItem(NOTIFY_KEY) === 'on'
    ? 'on'
    : 'off'
}

/** Call from a click: browsers only show the permission prompt for a user gesture. */
export async function enableNotifications(): Promise<NotifyState> {
  if (typeof Notification === 'undefined') return 'unsupported'
  if ((await Notification.requestPermission()) === 'granted') localStorage.setItem(NOTIFY_KEY, 'on')
  changed()
  return notifyState()
}

export function disableNotifications(): void {
  localStorage.removeItem(NOTIFY_KEY)
  changed()
}

function subscribe(l: () => void): () => void {
  listeners.add(l)
  return () => listeners.delete(l)
}

export function useNotifyState(): NotifyState {
  return useSyncExternalStore(subscribe, notifyState)
}

const NONE: PendingApproval[] = []

/** The open proposals, from the same query the overview page uses. */
export function usePendingApprovals(): { pending: PendingApproval[]; loaded: boolean } {
  const { data, isSuccess } = useQuery({
    queryKey: ['overview'],
    queryFn: api.overview,
    refetchInterval: (q) => (q.state.data?.pending_approvals.length ? 5_000 : 15_000),
  })
  return { pending: data?.pending_approvals ?? NONE, loaded: isSuccess }
}

/**
 * Notify once per proposal that shows up while the dashboard is open and not in view.
 * Proposals already open at page load are in the banner, so they don't notify.
 */
export function useApprovalNotifications(pending: PendingApproval[], loaded: boolean): void {
  const navigate = useNavigate()
  const seen = useRef<Set<string> | null>(null)
  useEffect(() => {
    if (!loaded) return
    const ids = pending.map((p) => p.action_id)
    if (seen.current === null) {
      seen.current = new Set(ids)
      return
    }
    for (const p of pending) {
      if (seen.current.has(p.action_id)) continue
      seen.current.add(p.action_id)
      if (notifyState() !== 'on' || document.visibilityState === 'visible') continue
      let n: Notification
      try {
        n = new Notification(`${p.service}: rollback needs a decision`, {
          body: `Back to ${p.target_revision}. Expires at ${utc(p.expires_at)} UTC.`,
          tag: p.action_id,
          requireInteraction: true,
        })
      } catch {
        // Chrome on Android only notifies through a service worker and throws here.
        // The banner still shows the proposal, so skip rather than take the page down.
        continue
      }
      n.onclick = () => {
        window.focus()
        void navigate(`/incidents/${p.incident_id}`)
        n.close()
      }
    }
  }, [pending, loaded, navigate])
}
