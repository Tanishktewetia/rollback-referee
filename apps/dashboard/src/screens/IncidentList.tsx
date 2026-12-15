import { useInfiniteQuery } from '@tanstack/react-query'
import { ChevronRight } from 'lucide-react'
import { useMemo } from 'react'
import { Link, useSearchParams } from 'react-router'
import { IncidentStateChip } from '../components/state'
import { Button, Empty, ErrorNote, Skeleton } from '../components/ui'
import { cx } from '../lib/cx'
import { useNow } from '../lib/hooks'
import { api } from '../lib/api'
import { ago, humanize, utcDate } from '../lib/format'
import type { IncidentState } from '../lib/types'

const FILTERS: { key: string; label: string; states: IncidentState[] }[] = [
  {
    key: 'active',
    label: 'Active',
    states: ['OPEN', 'INVESTIGATING', 'AWAITING_APPROVAL', 'REMEDIATING', 'VERIFYING'],
  },
  { key: 'approval', label: 'Needs approval', states: ['AWAITING_APPROVAL'] },
  { key: 'escalated', label: 'Escalated', states: ['ESCALATED'] },
  { key: 'resolved', label: 'Resolved', states: ['RESOLVED'] },
  { key: 'all', label: 'All', states: [] },
]

export function IncidentListScreen() {
  const [params, setParams] = useSearchParams()
  const filter = FILTERS.find((f) => f.key === params.get('filter')) ?? FILTERS[4]
  const now = useNow(15_000)

  const query = useInfiniteQuery({
    queryKey: ['incidents', filter.key],
    queryFn: ({ pageParam }) => api.incidents({ state: filter.states, cursor: pageParam }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
    // Poll every 5 s while anything on screen is still moving.
    refetchInterval: (q) =>
      q.state.data?.pages.some((p) => p.items.some((i) => i.active)) ? 5_000 : 30_000,
  })
  const items = useMemo(() => query.data?.pages.flatMap((p) => p.items) ?? [], [query.data])

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold">Incidents</h1>
          <p className="text-sm text-muted">Newest first. Times are UTC.</p>
        </div>
        <div role="tablist" aria-label="Filter incidents" className="flex flex-wrap gap-1">
          {FILTERS.map((f) => (
            <button
              key={f.key}
              role="tab"
              aria-selected={f.key === filter.key}
              onClick={() => setParams(f.key === 'all' ? {} : { filter: f.key })}
              className={cx(
                'min-h-9 cursor-pointer rounded-md px-3 text-sm transition-colors',
                f.key === filter.key
                  ? 'bg-raised text-fg ring-1 ring-inset ring-line-strong'
                  : 'text-muted hover:text-fg',
              )}
            >
              {f.label}
            </button>
          ))}
        </div>
      </div>

      {query.isError && <ErrorNote error={query.error} />}

      <div className="overflow-hidden rounded-lg border border-line bg-surface">
        <table className="w-full text-left text-sm">
          <caption className="sr-only">Incidents, {filter.label.toLowerCase()}</caption>
          <thead className="border-b border-line text-xs text-faint">
            <tr>
              <th scope="col" className="px-4 py-2.5 font-medium">State</th>
              <th scope="col" className="px-4 py-2.5 font-medium">Service</th>
              <th scope="col" className="px-4 py-2.5 font-medium">Symptom</th>
              <th scope="col" className="hidden px-4 py-2.5 font-medium md:table-cell">Opened</th>
              <th scope="col" className="hidden px-4 py-2.5 font-medium lg:table-cell">
                Last observation
              </th>
              <th scope="col" className="w-8 px-2"><span className="sr-only">Open</span></th>
            </tr>
          </thead>
          <tbody className="divide-y divide-line">
            {query.isPending &&
              Array.from({ length: 5 }, (_, i) => (
                <tr key={i}>
                  <td colSpan={6} className="px-4 py-3">
                    <Skeleton className="h-5 w-full" />
                  </td>
                </tr>
              ))}
            {items.map((i) => (
              <tr key={i.id} className="group relative transition-colors hover:bg-raised">
                <td className="px-4 py-3 align-top">
                  <IncidentStateChip state={i.state} />
                </td>
                <td className="px-4 py-3 align-top">
                  <div className="font-medium text-fg">{i.service}</div>
                  <div className="text-xs text-faint">{i.env}</div>
                </td>
                <td className="max-w-md px-4 py-3 align-top">
                  <Link
                    to={`/incidents/${i.id}`}
                    className="line-clamp-2 text-fg after:absolute after:inset-0 focus-visible:outline-none"
                  >
                    <span className="font-medium">{humanize(i.symptom)}</span>
                    <span className="block text-xs text-muted">{i.summary}</span>
                  </Link>
                  {i.escalation_reason && (
                    <div className="mt-0.5 line-clamp-1 text-xs text-bad">{i.escalation_reason}</div>
                  )}
                </td>
                <td className="hidden px-4 py-3 align-top text-muted md:table-cell">
                  <time dateTime={i.opened_at} title={utcDate(i.opened_at)}>
                    {utcDate(i.opened_at)}
                  </time>
                </td>
                <td className="hidden px-4 py-3 align-top text-muted lg:table-cell">
                  <time dateTime={i.updated_at}>{ago(i.updated_at, now)}</time>
                </td>
                <td className="px-2 py-3 align-top text-faint">
                  <ChevronRight className="size-4 group-hover:text-fg" aria-hidden />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {!query.isPending && items.length === 0 && (
          <Empty>No incidents match “{filter.label}”.</Empty>
        )}
      </div>
      {query.hasNextPage && (
        <div className="flex justify-center">
          <Button onClick={() => void query.fetchNextPage()} disabled={query.isFetchingNextPage}>
            {query.isFetchingNextPage ? 'Loading…' : 'Load older incidents'}
          </Button>
        </div>
      )}
    </div>
  )
}
