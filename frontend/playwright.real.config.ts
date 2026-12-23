import { randomUUID } from 'node:crypto';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { defineConfig, devices } from '@playwright/test';

// The backend's throwaway data dir (scripts/run_browser_backend.py makes it). Named here, once per run (workers inherit the
// environment), so the reporter can remove it when the backend was killed before it could: always the case on Windows.
process.env.THEMIS_BROWSER_DATA_DIR ??= join(tmpdir(), `themis-browser-${randomUUID()}`);

export default defineConfig({
  testDir: './e2e-real',
  fullyParallel: false,
  workers: 1,
  outputDir: './test-results/real-backend',
  reporter: [['list'], ['./scripts/leaveNothing.ts', { alsoRemove: process.env.THEMIS_BROWSER_DATA_DIR }]],
  retries: 0,
  timeout: 90000,
  use: { baseURL: 'http://127.0.0.1:18071', trace: 'retain-on-failure' },
  projects: [{ name: 'real-backend', use: { ...devices['Desktop Chrome'] } }],
  webServer: {
    command: `${process.env.THEMIS_TEST_PYTHON ?? 'python'} ../scripts/run_browser_backend.py`,
    url: 'http://127.0.0.1:18071/api/v1/health',
    reuseExistingServer: false,
    gracefulShutdown: { signal: 'SIGTERM', timeout: 10000 },
    timeout: 120000,
  },
});
