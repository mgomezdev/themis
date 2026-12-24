// Playwright reporter: a test run leaves nothing on the developer's disk (docs/agent/conventions.md, "Tests clean up").
//   - a passing run removes its output folder (test-results/); a failing one keeps it, for its traces and screenshots, until
//     the next run, which Playwright starts by emptying it
//   - `alsoRemove` (the real backend's scratch data dir) goes either way
// It does this in `onExit`, after Playwright has stopped its web servers: nothing holds the files open by then.
import { existsSync, readdirSync, rmdirSync, rmSync } from 'node:fs';
import { basename, dirname } from 'node:path';
import type { FullConfig, FullResult, Reporter } from '@playwright/test/reporter';

function remove(path: string) {
  try {
    rmSync(path, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 });   // Windows: a closing process still holds it
  } catch (e) {
    console.log(`could not remove ${path}: ${(e as Error).message}`);
  }
}

export default class LeaveNothing implements Reporter {
  private outputDirs: string[] = [];
  private passed = false;
  private ran = false;

  constructor(private options: { alsoRemove?: string } = {}) {}

  onBegin(config: FullConfig) {
    this.outputDirs = [...new Set(config.projects.map(p => p.outputDir))];
  }

  onTestBegin() {
    this.ran = true;
  }

  onEnd(result: FullResult) {
    this.passed = result.status === 'passed';
  }

  onExit(): Promise<void> {
    if (this.options.alsoRemove) remove(this.options.alsoRemove);
    if (!this.ran) return Promise.resolve();   // --list: what is there is an earlier run's, maybe a failed one's
    for (const dir of this.outputDirs) {
      if (!this.passed) {
        if (existsSync(dir)) console.log(`kept the failed run's output: ${dir}`);
        continue;
      }
      remove(dir);
      const parent = dirname(dir);          // test-results/real-backend: the shared parent goes too once it is empty
      if (basename(parent) === 'test-results' && existsSync(parent) && readdirSync(parent).length === 0) rmdirSync(parent);
    }
    return Promise.resolve();
  }

  printsToStdio() {
    return false;
  }
}
