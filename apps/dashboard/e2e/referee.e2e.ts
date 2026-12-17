import { expect, test, type Page } from '@playwright/test'

// Needs a stack with two replayed incidents (see e2e/README.md):
//   revision_regression_01 -> AWAITING_APPROVAL with an eligible rollback
//   shared_dependency_01   -> ESCALATED, rollback blocked by policy

async function signIn(page: Page, role: 'operator' | 'viewer', email: string) {
  await page.goto('/')
  await page.getByLabel('Email').fill(email)
  await page.getByRole('radio', { name: role }).check()
  await page.getByRole('button', { name: /sign in/i }).click()
  await expect(page.getByRole('heading', { name: 'Overview' })).toBeVisible()
  await page.goto('/incidents')
  await expect(page.getByRole('table')).toBeVisible()
}

async function openIncident(page: Page, state: string) {
  const row = page.getByRole('row').filter({ hasText: state }).first()
  await expect(row).toBeVisible()
  await row.getByRole('link').first().click()
  await expect(page.getByRole('heading', { name: 'Decision' }).or(page.getByText('Rollback blocked by policy'))).toBeVisible()
}

test('the production build loads its own fonts without breaking the CSP', async ({ page }) => {
  const violations: string[] = []
  page.on('console', (m) => {
    if (m.type() === 'error' && m.text().includes('Content Security Policy')) violations.push(m.text())
  })
  await page.goto('/')
  await expect(page.getByRole('heading', { name: 'Sign in' })).toBeVisible()
  const fonts = await page.evaluate(async () => {
    await document.fonts.ready
    return [...document.fonts].filter((f) => f.status === 'loaded').map((f) => f.family)
  })
  expect(fonts).toContain('Inter Variable')
  expect(violations).toEqual([])
})

test('a viewer sees the proposal but cannot approve it', async ({ page }) => {
  await signIn(page, 'viewer', 'e2e-viewer@example.com')
  await openIncident(page, 'Awaiting approval')
  await expect(page.getByText('Suspect revision checkout-00042-vop')).toBeVisible()
  await expect(page.getByText('checkout-00041-kel: 50% -> 100%, checkout-00042-vop: 50% -> 0%')).toBeVisible()
  await expect(page.getByText('Viewers can read the proposal; an operator approves or rejects it.')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Approve' })).toHaveCount(0)
})

test('a blocked incident shows every reason and no approve button', async ({ page }) => {
  await signIn(page, 'viewer', 'e2e-viewer@example.com')
  await openIncident(page, 'Escalated')
  await expect(page.getByText('Rollback blocked by policy')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Approve' })).toHaveCount(0)
  // The decision trace names the gates that blocked it, with what they measured.
  await page.getByRole('navigation', { name: 'Incident sections' }).getByRole('link', { name: 'Decision trace' }).click()
  await expect(page.getByText(/Stopped at policy gates: \d of 8 gates blocked the rollback/)).toBeVisible()
  // The innermost match is the gate itself; the outer one is the whole policy stage.
  const signal = page.getByRole('listitem').filter({ hasText: 'Revision signal' }).last()
  await expect(signal.getByText('blocked', { exact: true })).toBeAttached()
  await expect(signal.getByRole('row', { name: /Suspect vs previous/ })).toBeVisible()
})

// Changes the shared incident, so it runs in its own project after the read-only ones.
test('an operator approves the rollback and the incident moves on @approves', async ({ page }) => {
  await signIn(page, 'operator', 'e2e-operator@example.com')
  await openIncident(page, 'Awaiting approval')
  await page.getByRole('button', { name: 'Approve' }).click()
  await page.getByRole('button', { name: 'Confirm rollback' }).click()
  await expect(page.getByText('Approved').first()).toBeVisible()
  // The executor applies the change and verification starts.
  await expect(page.getByRole('region', { name: 'Rollback' }).getByText('applied')).toBeVisible({ timeout: 60_000 })
  await page.getByRole('navigation', { name: 'Incident sections' }).getByRole('link', { name: 'Timeline' }).click()
  await expect(page.getByText('Traffic update sent')).toBeVisible()
  await expect(page.getByText('Traffic change applied')).toBeVisible()
  // The trace reads the same run as stages: decided, executed, now verifying.
  await page.getByRole('navigation', { name: 'Incident sections' }).getByRole('link', { name: 'Decision trace' }).click()
  await expect(page.getByText('Approved by e2e-operator@example.com')).toBeVisible()
  await expect(page.getByText('Traffic moved on Cloud Run')).toBeVisible()
  await expect(page.getByRole('link', { name: /Verification/ })).toBeVisible()
  // The decision is in the fleet-wide audit log too, under the operator who made it.
  await page.goto('/audit?actor=e2e-operator')
  await expect(page.getByRole('cell', { name: /Action approved/ }).first()).toBeVisible()
})
