// Sends the alert storm that rr_sim.load builds (`--sender k6`): every message in the
// file, in file order (closes first), over CONCURRENCY connections, from inside the
// compose network. rr_sim.load does everything else: building the messages, killing a
// worker mid-drain and checking the database afterwards.
import http from 'k6/http'
import exec from 'k6/execution'
import { SharedArray } from 'k6/data'

const EDGE = __ENV.EDGE || 'http://edge:8080'
const messages = new SharedArray('messages', () => JSON.parse(open(__ENV.MESSAGES)))

export const options = {
  scenarios: {
    storm: {
      executor: 'shared-iterations',
      vus: Number(__ENV.CONCURRENCY || 64),
      iterations: messages.length,
      maxDuration: '5m',
    },
  },
  summaryTrendStats: ['avg', 'med', 'p(95)', 'p(99)', 'max'],
}

export default function () {
  const m = messages[exec.scenario.iterationInTest]
  http.post(`${EDGE}/internal/alerts/pubsub`, JSON.stringify(m), {
    headers: { 'content-type': 'application/json' },
  })
}
