import type {
  AuditFilters,
  AuditPage,
  DecisionResult,
  EvidenceRow,
  IncidentDetail,
  IncidentPage,
  IncidentState,
  Me,
  Overview,
  ServiceActivity,
  TimelineEvent,
} from './types'

// Same origin by default: Vite proxies /v1 to the API in development, and the
// production build sets VITE_API_URL to the API's URL.
const BASE = (import.meta.env.VITE_API_URL ?? '').replace(/\/$/, '')

export class ApiError extends Error {
  readonly status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

type TokenSource = () => Promise<string | null>
let tokenSource: TokenSource = async () => null
let onUnauthorized: () => void = () => {}

export function configureApi(source: TokenSource, unauthorized: () => void): void {
  tokenSource = source
  onUnauthorized = unauthorized
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const token = await tokenSource()
  const headers = new Headers(init.headers)
  if (token) headers.set('Authorization', `Bearer ${token}`)
  if (init.body) headers.set('Content-Type', 'application/json')
  const res = await fetch(`${BASE}${path}`, { ...init, headers })
  if (res.status === 401) onUnauthorized()
  if (!res.ok) {
    let message = res.statusText
    try {
      const body = await res.json()
      message = typeof body.detail === 'string' ? body.detail : JSON.stringify(body.detail)
    } catch {
      // not JSON: keep the status text
    }
    throw new ApiError(res.status, message)
  }
  const type = res.headers.get('content-type') ?? ''
  return (type.includes('application/json') ? res.json() : res.text()) as Promise<T>
}

function auditQuery(filters: AuditFilters, cursor?: number | null): URLSearchParams {
  const q = new URLSearchParams()
  for (const [k, v] of Object.entries(filters)) if (v?.trim()) q.set(k, v.trim())
  if (cursor) q.set('cursor', String(cursor))
  return q
}

export const api = {
  me: () => request<Me>('/v1/me'),
  devSession: (email: string, role: 'viewer' | 'operator') =>
    request<{ token: string; expires_in_s: number; me: Me }>('/v1/dev/session', {
      method: 'POST',
      body: JSON.stringify({ email, role }),
    }),
  incidents: (params: {
    state?: IncidentState[]
    q?: string
    cursor?: string | null
    limit?: number
  }) => {
    const q = new URLSearchParams()
    for (const s of params.state ?? []) q.append('state', s)
    if (params.q?.trim()) q.set('q', params.q.trim())
    if (params.cursor) q.set('cursor', params.cursor)
    q.set('limit', String(params.limit ?? 50))
    return request<IncidentPage>(`/v1/incidents?${q}`)
  },
  overview: () => request<Overview>('/v1/overview'),
  audit: (filters: AuditFilters, cursor?: number | null) =>
    request<AuditPage>(`/v1/audit?${auditQuery(filters, cursor)}`),
  auditTypes: () => request<string[]>('/v1/audit/types'),
  auditCsv: (filters: AuditFilters) => request<string>(`/v1/audit.csv?${auditQuery(filters)}`),
  services: () => request<ServiceActivity[]>('/v1/services'),
  incident: (id: string) => request<IncidentDetail>(`/v1/incidents/${id}`),
  timeline: (id: string) => request<TimelineEvent[]>(`/v1/incidents/${id}/timeline`),
  evidence: (investigationId: string) =>
    request<EvidenceRow[]>(`/v1/investigations/${investigationId}/evidence`),
  report: (id: string) => request<string>(`/v1/incidents/${id}/report`),
  decide: (
    actionId: string,
    body: {
      decision: 'approve' | 'reject'
      proposal_hash: string
      expected_version: number
      reason?: string
    },
  ) =>
    request<DecisionResult>(`/v1/actions/${actionId}/decision`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  rerun: (incidentId: string, idempotencyKey: string) =>
    request<{ investigation_id: string; attempt: number }>(
      `/v1/incidents/${incidentId}/investigations`,
      { method: 'POST', headers: { 'Idempotency-Key': idempotencyKey } },
    ),
}
