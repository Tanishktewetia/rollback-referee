import { defineConfig, devices } from '@playwright/test'

// Browser tests against a running stack (docker compose): the real nginx-served build,
// the real API through its /v1 proxy, real workers and executor. See e2e/README.md.
export default defineConfig({
  testDir: './e2e',
  testMatch: '**/*.e2e.ts',
  timeout: 90_000,
  expect: { timeout: 30_000 },
  retries: process.env.CI ? 1 : 0,
  reporter: process.env.CI ? [['list'], ['html', { open: 'never' }]] : 'list',
  use: {
    baseURL: process.env.DASHBOARD_URL ?? 'http://localhost:3000',
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
  },
  // The approval test changes the shared incident, so it runs last, once, on desktop.
  projects: [
    { name: 'desktop', use: { ...devices['Desktop Chrome'] }, grepInvert: /@approves/ },
    { name: 'mobile', use: { ...devices['Pixel 7'] }, grepInvert: /@approves/ },
    {
      name: 'approval',
      use: { ...devices['Desktop Chrome'] },
      grep: /@approves/,
      dependencies: ['desktop', 'mobile'],
    },
  ],
})
