import { ArrowRight, Clock } from 'lucide-react'
import { Link, useLocation } from 'react-router'
import { useApprovalNotifications, usePendingApprovals } from '../lib/alerts'
import { countdown } from '../lib/format'
import { useNow } from '../lib/hooks'

/**
 * Under the header on every page: the rollback that expires soonest. Hidden on the
 * overview, which lists them all, and on the incident it points at.
 */
export function ApprovalBanner() {
  const { pathname } = useLocation()
  const { pending, loaded } = usePendingApprovals()
  useApprovalNotifications(pending, loaded)
  const now = useNow(1000)
  const shown = pending.filter(
    (p) => pathname !== `/incidents/${p.incident_id}` && new Date(p.expires_at).getTime() > now,
  )
  if (pathname === '/overview' || shown.length === 0) return null
  const [first] = shown
  return (
    <section
      aria-label="Rollback waiting for a decision"
      className="border-b border-warn/40 bg-warn-bg"
    >
      <div className="mx-auto flex max-w-7xl flex-wrap items-center gap-x-3 gap-y-1 px-4 py-2 text-sm sm:px-6">
        <span className="font-medium text-warn">
          {first.service} rollback needs a decision
          {shown.length > 1 && <span className="font-normal"> (+{shown.length - 1} more)</span>}
        </span>
        <span className="flex items-center gap-1.5 tabular-nums text-warn">
          <Clock className="size-4" aria-hidden />
          expires in {countdown(new Date(first.expires_at).getTime() - now)}
        </span>
        <Link
          to={`/incidents/${first.incident_id}`}
          className="ml-auto inline-flex min-h-8 items-center gap-1 rounded-md px-2 font-medium text-warn underline-offset-2 hover:underline"
        >
          Review
          <ArrowRight className="size-4" aria-hidden />
        </Link>
      </div>
    </section>
  )
}
