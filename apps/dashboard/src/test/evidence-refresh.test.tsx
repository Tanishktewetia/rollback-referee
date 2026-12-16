import { waitFor } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { IncidentDetailScreen } from '../screens/IncidentDetail'
import { detail, evidence } from './fixtures'
import { renderWithProviders } from './render'

const auth = vi.hoisted(() => ({ canDecide: true }))
vi.mock('../lib/session', () => ({ useAuth: () => auth }))

let status = 'running'
const evidenceCalls: string[] = []
vi.mock('../lib/api', async (importOriginal) => {
  const real = await importOriginal<typeof import('../lib/api')>()
  return {
    ...real,
    api: {
      ...real.api,
      incident: async () => {
        const d = detail()
        return { ...d, investigation: { ...d.investigation!, status } }
      },
      timeline: async () => [],
      evidence: async () => {
        evidenceCalls.push(status)
        return status === 'completed' ? evidence : []
      },
    },
  }
})

describe('incident detail evidence', () => {
  it('fetches evidence again once a running investigation completes', async () => {
    // EC-UI-003: the first fetch can land before the worker has written any rows. With
    // the rows cached forever, the chips and charts stayed empty after the report arrived.
    const { client } = renderWithProviders(<IncidentDetailScreen tab="overview" />)
    await waitFor(() => expect(evidenceCalls).toEqual(['running']))
    status = 'completed'
    await client.invalidateQueries({ queryKey: ['incident'] }) // the 5 s poll
    await waitFor(() => expect(evidenceCalls).toEqual(['running', 'completed']))
  })
})
