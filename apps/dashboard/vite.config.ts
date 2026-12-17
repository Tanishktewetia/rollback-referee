/// <reference types="vitest/config" />
import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// In development the dashboard calls the API on its own origin and Vite forwards /v1
// to it, so no CORS setup is needed locally. API_PROXY_TARGET points at the API
// (http://localhost:8000 by default, http://api:8000 inside docker compose).
const target = process.env.API_PROXY_TARGET ?? 'http://localhost:8000'

export default defineConfig({
  plugins: [react(), tailwindcss()],
  // Never inline assets as data: URIs. The CSP allows fonts only from 'self', so an
  // inlined font subset would be blocked in production and fall back silently.
  build: { assetsInlineLimit: 0 },
  server: { port: 5173, proxy: { '/v1': { target, changeOrigin: true } } },
  preview: { port: 4173, proxy: { '/v1': { target, changeOrigin: true } } },
  test: {
    environment: 'jsdom',
    setupFiles: ['./src/test/setup.ts'],
    include: ['src/**/*.test.{ts,tsx}'],
    css: false,
  },
})
