// One "client machine" of operators reading the dashboard API, driven by rr_sim.stress.
// Each client container has its own IP on the `internet` network and its own set of
// identities (IDENTITIES distinct viewer accounts, each signed in separately).
// Arrival rate ramps through STAGES (k6 ramping-arrival-rate), so the request rate is set
// by the test, not by how fast the server answers: a slow server builds a queue instead of
// quietly lowering the load. Per-request results go to a CSV that rr_sim.stress turns into
// a rate-vs-latency curve.
import http from 'k6/http'
import { check } from 'k6'

const EDGE = __ENV.EDGE || 'http://edge:8080'
const CLIENT = __ENV.CLIENT || 'client-1'
const IDENTITIES = Number(__ENV.IDENTITIES || 25)

export const options = {
  discardResponseBodies: true,
  scenarios: {
    viewers: {
      ...(__ENV.STEADY_RATE
        ? {
            executor: 'constant-arrival-rate',
            rate: Number(__ENV.STEADY_RATE),
            duration: __ENV.STEADY_DURATION,
          }
        : {
            executor: 'ramping-arrival-rate',
            startRate: Number(__ENV.RATE_START || 10),
            stages: JSON.parse(__ENV.STAGES || '[{"target":50,"duration":"60s"}]'),
          }),
      timeUnit: '1s',
      preAllocatedVUs: Number(__ENV.VUS || 100),
      maxVUs: Number(__ENV.MAX_VUS || 600),
    },
  },
  tags: { client: CLIENT },
  summaryTrendStats: ['avg', 'med', 'p(95)', 'p(99)', 'max'],
}

const json = { headers: { 'content-type': 'application/json' }, responseType: 'text' }

export function setup() {
  const tokens = []
  for (let i = 0; i < IDENTITIES; i++) {
    const r = http.post(
      `${EDGE}/v1/dev/session`,
      JSON.stringify({ email: `${CLIENT}-viewer-${i}@example.com`, role: 'viewer' }),
      json,
    )
    if (r.status !== 200) throw new Error(`login failed: ${r.status}`)
    tokens.push(r.json('token'))
  }
  const list = http.get(`${EDGE}/v1/incidents?limit=100`, {
    headers: { authorization: `Bearer ${tokens[0]}` },
    responseType: 'text',
  })
  const ids = list.json('items').map((i) => i.id)
  if (!ids.length) throw new Error('no incidents to read; seed some first')
  return { tokens, ids }
}

export default function (data) {
  const token = data.tokens[__VU % data.tokens.length]
  const params = { headers: { authorization: `Bearer ${token}` } }
  const id = data.ids[Math.floor(Math.random() * data.ids.length)]
  const roll = Math.random()
  let url
  let name
  if (roll < 0.3) {
    url = `${EDGE}/v1/incidents?limit=50`
    name = 'list'
  } else if (roll < 0.8) {
    url = `${EDGE}/v1/incidents/${id}`
    name = 'detail'
  } else {
    url = `${EDGE}/v1/incidents/${id}/timeline`
    name = 'timeline'
  }
  params.tags = { name }
  const res = http.get(url, params)
  check(res, { 'status 200': (r) => r.status === 200 })
}
