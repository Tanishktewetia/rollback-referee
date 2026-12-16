// One "client machine" of on-call operators racing to decide the same proposals, driven
// by rr_sim.stress. IDENTITIES distinct operator accounts each sign in, then every
// iteration picks a random open proposal and sends approve (or, REJECT_SHARE of the
// time, reject) with the hash and version it read. Many clients run this at once against
// the same proposals.
//
// Correct behaviour: each proposal ends with exactly one decision. A request either wins
// (200), repeats the winning decision (200, idempotent), or loses (409). Anything else is
// a failure. rr_sim.stress then checks the database and the region: one decision per
// action, and one traffic write if and only if the decision was approve.
import http from 'k6/http'
import { check } from 'k6'
import { Counter, Trend } from 'k6/metrics'

const EDGE = __ENV.EDGE || 'http://edge:8080'
const CLIENT = __ENV.CLIENT || 'client-ops'
const IDENTITIES = Number(__ENV.IDENTITIES || 10)
const REJECT_SHARE = Number(__ENV.REJECT_SHARE || 0.1)

const won = new Counter('decision_200')
const lost = new Counter('decision_409')
const other = new Counter('decision_other')
const latency = new Trend('decision_duration', true)

export const options = {
  scenarios: {
    operators: {
      executor: 'constant-arrival-rate',
      rate: Number(__ENV.RATE || 50),
      timeUnit: '1s',
      duration: `${__ENV.SECONDS || 30}s`,
      preAllocatedVUs: Number(__ENV.VUS || 50),
      maxVUs: Number(__ENV.MAX_VUS || 200),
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
      JSON.stringify({ email: `${CLIENT}-operator-${i}@example.com`, role: 'operator' }),
      json,
    )
    if (r.status !== 200) throw new Error(`login failed: ${r.status}`)
    tokens.push(r.json('token'))
  }
  // Every machine races the same snapshot, even if another machine finishes login first.
  // Never pick up proposals left by a different scenario.
  const actions = JSON.parse(__ENV.ACTIONS || '[]')
  if (!actions.length) throw new Error('no open proposals to decide')
  return { tokens, actions }
}

export default function (data) {
  const token = data.tokens[__VU % data.tokens.length]
  const a = data.actions[Math.floor(Math.random() * data.actions.length)]
  const decision = Math.random() < REJECT_SHARE ? 'reject' : 'approve'
  const res = http.post(
    `${EDGE}/v1/actions/${a.id}/decision`,
    JSON.stringify({
      decision,
      proposal_hash: a.hash,
      expected_version: a.version,
      reason: `${CLIENT} load test`,
    }),
    {
      headers: { 'content-type': 'application/json', authorization: `Bearer ${token}` },
      responseType: 'none',
      tags: { name: 'decision' },
    },
  )
  latency.add(res.timings.duration)
  if (res.status === 200) won.add(1)
  else if (res.status === 409) lost.add(1)
  else other.add(1)
  check(res, { 'decided or lost the race': (r) => r.status === 200 || r.status === 409 })
}
