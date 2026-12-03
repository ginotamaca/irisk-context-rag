// The end-to-end test: the built page, served by the real Python app (tests/ui_server.py) over
// synthetic documents, in a real browser. Run with: npm run e2e (after npm run build).
import { defineConfig } from '@playwright/test';

const PORT = 8765;
// Edge, which Windows already has, so Playwright downloads no browser. PLAYWRIGHT_CHANNEL picks
// another installed one, such as chrome, and an empty value Playwright's own Chromium.
const channel = process.env.PLAYWRIGHT_CHANNEL ?? 'msedge';

export default defineConfig({
  testDir: './e2e',
  outputDir: './test-results',
  timeout: 30_000,
  retries: 0,
  reporter: 'list',
  use: {
    baseURL: `http://127.0.0.1:${PORT}`,
    channel: channel || undefined,
    headless: true,
  },
  webServer: {
    command: `uv run python -m tests.ui_server ${PORT}`,
    cwd: '..',
    url: `http://127.0.0.1:${PORT}/api/status`,
    reuseExistingServer: false,
    timeout: 120_000,
  },
});
