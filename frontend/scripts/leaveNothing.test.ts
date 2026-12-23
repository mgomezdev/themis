// @vitest-environment node
import { existsSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import type { FullConfig, FullResult } from '@playwright/test/reporter';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import LeaveNothing from './leaveNothing';

let root: string;
beforeEach(() => { root = mkdtempSync(join(tmpdir(), 'themis-leave-nothing-')); vi.spyOn(console, 'log').mockImplementation(() => {}); });
afterEach(() => { vi.restoreAllMocks(); rmSync(root, { recursive: true, force: true }); });

/** Runs the reporter over an output folder and a scratch data dir that both hold a file. */
async function run(status: FullResult['status'], outputDir = join(root, 'test-results', 'real-backend'), tests = 1) {
  const data = join(root, 'data');
  for (const dir of [outputDir, data]) { mkdirSync(dir, { recursive: true }); writeFileSync(join(dir, 'x'), 'x'); }
  const reporter = new LeaveNothing({ alsoRemove: data });
  reporter.onBegin({ projects: [{ outputDir }, { outputDir }] } as unknown as FullConfig);
  for (let n = 0; n < tests; n++) reporter.onTestBegin();
  reporter.onEnd({ status } as FullResult);
  await reporter.onExit();
  return { output: existsSync(outputDir), data: existsSync(data) };
}

it('never removes a data folder named from outside', async () => {
  vi.stubEnv('THEMIS_BROWSER_DATA_DIR', root);
  vi.resetModules();
  const { default: config } = await import('../playwright.real.config');
  const [, options] = (config.reporter as [string, { alsoRemove: string }][])[1]!;
  expect(options.alsoRemove).not.toBe(root);
  expect(existsSync(options.alsoRemove)).toBe(false);
  expect(process.env.THEMIS_BROWSER_DATA_DIR).toBe(options.alsoRemove);         // the one the backend makes is the one that goes
  vi.unstubAllEnvs();
});

describe('the Playwright clean-up reporter', () => {
  it('removes the output of a passing run, and test-results/ once nothing else is in it', async () => {
    expect(await run('passed')).toEqual({ output: false, data: false });
    expect(existsSync(join(root, 'test-results'))).toBe(false);
  });

  it('leaves an earlier run\'s output alone when no test ran, as with --list', async () => {
    expect(await run('passed', undefined, 0)).toEqual({ output: true, data: false });
  });

  it('leaves another run\'s output in test-results/ alone', async () => {
    mkdirSync(join(root, 'test-results', 'other'), { recursive: true });
    await run('passed');
    expect(existsSync(join(root, 'test-results', 'other'))).toBe(true);
  });

  it('never removes the parent of an output folder set elsewhere', async () => {
    await run('passed', join(root, 'elsewhere', 'out'));
    expect(existsSync(join(root, 'elsewhere'))).toBe(true);
  });

  it.each(['failed', 'interrupted', 'timedout'] as const)('keeps the evidence of a %s run, not its scratch data', async status => {
    expect(await run(status)).toEqual({ output: true, data: false });
    expect(console.log).toHaveBeenCalledWith(expect.stringContaining('test-results'));
  });
});
