import { useQuery } from '@tanstack/react-query'
import { ArrowRight, CircleAlert, CircleCheck } from 'lucide-react'
import { Link } from 'react-router'
import { Badge, ErrorNote, Mono, Skeleton } from '../components/ui'
import { api } from '../lib/api'
import { ago, utcDate } from '../lib/format'
import { useNow } from '../lib/hooks'
import type { ServiceActivity } from '../lib/types'

export function ServicesScreen() {
  const now = useNow(30_000)
  const services = useQuery({ queryKey: ['services'], queryFn: api.services, refetchInterval: 30_000 })

  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-xl font-semibold tracking-tight">Services</h1>
        <p className="text-sm text-muted">
          The allowlist: an alert for a service not listed here never opens an incident. Counts
          cover the last 14 UTC days.
        </p>
      </div>
      {services.isError && <ErrorNote error={services.error} />}
      {services.isPending ? (
        <div className="grid gap-3 md:grid-cols-2">
          <Skeleton className="h-40" />
          <Skeleton className="h-40" />
        </div>
      ) : services.data?.length === 0 ? (
        <p className="rounded-lg border border-line bg-surface px-4 py-8 text-center text-sm text-muted">
          No service is registered yet. Seed one with <Mono>python -m rr_api.cli seed</Mono>.
        </p>
      ) : (
        <ul className="grid gap-3 md:grid-cols-2" aria-label="Services">
          {services.data?.map((s) => <ServiceCard key={s.id} s={s} now={now} />)}
        </ul>
      )}
    </div>
  )
}

function ServiceCard({ s, now }: { s: ServiceActivity; now: number }) {
  const incident = s.active_incidents > 0
  return (
    <li className="flex flex-col rounded-lg border border-line bg-surface">
      <div className="flex items-start justify-between gap-3 border-b border-line px-4 py-3">
        <div className="min-w-0">
          <h2 className="truncate font-semibold">{s.name}</h2>
          <p className="truncate text-xs text-faint">
            <Mono>
              {s.project}/{s.region}
            </Mono>{' '}
            · {s.env}
          </p>
        </div>
        {incident ? (
          <Badge tone="bad">
            <CircleAlert className="size-3.5" aria-hidden />
            {s.active_incidents} active
          </Badge>
        ) : (
          <Badge tone="ok">
            <CircleCheck className="size-3.5" aria-hidden />
            No open incident
          </Badge>
        )}
      </div>
      <dl className="grid flex-1 grid-cols-3 gap-3 px-4 py-3 text-sm">
        <div>
          <dt className="text-xs text-faint">Incidents</dt>
          <dd className="font-medium tabular-nums">{s.incidents_in_window}</dd>
        </div>
        <div>
          <dt className="text-xs text-faint">Rollbacks</dt>
          <dd className="font-medium tabular-nums">{s.rollbacks_in_window}</dd>
        </div>
        <div className="min-w-0">
          <dt className="text-xs text-faint">Last incident</dt>
          <dd className="truncate" title={s.last_incident_at ? utcDate(s.last_incident_at) : undefined}>
            {s.last_incident_at ? ago(s.last_incident_at, now) : 'never'}
          </dd>
        </div>
        <div>
          <dt className="text-xs text-faint">Rollback</dt>
          <dd>{s.rollback_enabled ? 'enabled' : <span className="text-warn">disabled</span>}</dd>
        </div>
        <div>
          <dt className="text-xs text-faint">Probe</dt>
          <dd>{s.probe_configured ? 'configured' : <span className="text-warn">none</span>}</dd>
        </div>
        <div className="min-w-0">
          <dt className="text-xs text-faint">Owner</dt>
          <dd className="truncate">{s.owner || <span className="text-faint">not set</span>}</dd>
        </div>
      </dl>
      <div className="flex items-center justify-between border-t border-line px-4 py-2 text-xs text-faint">
        <span>
          Policy <Mono>{s.policy_version}</Mono>
        </span>
        <Link
          to={`/incidents?q=${encodeURIComponent(s.name)}`}
          className="inline-flex min-h-8 items-center gap-1 font-medium text-info hover:underline"
        >
          Incidents for {s.name}
          <ArrowRight className="size-3.5" aria-hidden />
        </Link>
      </div>
    </li>
  )
}
