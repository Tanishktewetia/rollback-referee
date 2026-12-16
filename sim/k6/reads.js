// The `reads` load shape from rr_sim.load, run by k6 inside the compose network:
// 100 operators, 30% list / 50% detail / 20% timeline, 0-200 ms think time, 60 s.
// Same pass thresholds as rr_sim.load (fixed before any run): no errors, p95 < 800 ms,
// p99 < 2000 ms. It exists to take the Python client and Docker Desktop's port
// forwarding out of the measurement.
//   python -m rr_sim.load reads --sender k6     (or run it by hand:)
//   docker run --rm --network rr-sim_default -v "$PWD/sim/k6:/k6" grafana/k6 run /k6/reads.js
import http from 'k6/http'
import { check, sleep } from 'k6'

const EDGE = __ENV.EDGE || 'http://edge:8080'

export const options = {
  scenarios: {
    operators: {
      executor: 'constant-vus',
      vus: Number(__ENV.USERS || 100),
      duration: `${__ENV.SECONDS || 60}s`,
    },
  },
  thresholds: {
    http_req_failed: ['rate==0'],
    http_req_duration: ['p(95)<800', 'p(99)<2000'],
  },
  summaryTrendStats: ['avg', 'med', 'p(95)', 'p(99)', 'max'],
}

export function setup() {
  const login = http.post(
    `${EDGE}/v1/dev/session`,
    JSON.stringify({ email: 'sim-k6-viewer@example.com', role: 'viewer' }),
    { headers: { 'content-type': 'application/json' } },
  )
  const token = login.json('token')
  const list = http.get(`${EDGE}/v1/incidents?limit=100`, {
    headers: { authorization: `Bearer ${token}` },
  })
  const ids = list.json('items').map((i) => i.id)
  if (!ids.length) throw new Error('no incidents to read; run the scenarios or the storm first')
  return { token, ids }
}

export default function (data) {
  const params = { headers: { authorization: `Bearer ${data.token}` } }
  const roll = Math.random()
  const id = data.ids[Math.floor(Math.random() * data.ids.length)]
  let url
  if (roll < 0.3) url = `${EDGE}/v1/incidents?limit=50`
  else if (roll < 0.8) url = `${EDGE}/v1/incidents/${id}`
  else url = `${EDGE}/v1/incidents/${id}/timeline`
  const res = http.get(url, params)
  check(res, { 'status 200': (r) => r.status === 200 })
  sleep(Math.random() * 0.2)
}
