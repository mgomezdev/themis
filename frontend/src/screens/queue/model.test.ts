import { describe, it, expect } from 'vitest';
import { needsPlateClear, printersToClear, sortJobs, START_GRACE_MS } from './model';
import type { ApiJob } from '../../api/queue';
import { asPrinterId } from '../../api/ids';

const NOW = Date.parse('2026-12-19T12:00:00Z');
const ago = (ms: number) => new Date(NOW - ms).toISOString();

function job(status: ApiJob['status'], printer: number | null, updatedAgoMs = START_GRACE_MS + 1) {
  return { status, assigned_printer_id: printer == null ? null : asPrinterId(printer), updated_at: ago(updatedAgoMs) };
}
const printer = (id: string, status: string, awaitingPlateClear: boolean) => ({ id, awaitingPlateClear, confirmedIdle: status === 'idle' });

describe('needsPlateClear', () => {
  it('is true for a printing job whose printer went idle with the plate gate set', () => {
    expect(needsPlateClear(job('printing', 1), printer('1', 'idle', true), NOW)).toBe(true);
    expect(needsPlateClear(job('paused', 1), printer('1', 'idle', true), NOW)).toBe(true);
  });

  it('is false inside the start grace window (the gate is set before a start is sent)', () => {
    expect(needsPlateClear(job('printing', 1, START_GRACE_MS - 1000), printer('1', 'idle', true), NOW)).toBe(false);
  });

  it('is false while the printer is still printing, has no gate, or is offline', () => {
    expect(needsPlateClear(job('printing', 1), printer('1', 'printing', true), NOW)).toBe(false);
    expect(needsPlateClear(job('printing', 1), printer('1', 'idle', false), NOW)).toBe(false);
  });

  it('never asks for a clear when telemetry has not confirmed the printer stopped', () => {
    // fleet `status` falls back to 'idle' when no live state is reported; that must not read as a finished print
    const unreported = { id: '1', status: 'idle', awaitingPlateClear: true };
    expect(needsPlateClear(job('printing', 1), unreported, NOW)).toBe(false);
    expect(needsPlateClear(job('printing', 1), { ...unreported, confirmedIdle: false }, NOW)).toBe(false);
    expect(printersToClear([unreported], [])).toEqual([]);
    expect(needsPlateClear(job('printing', 1), printer('1', 'offline', true), NOW)).toBe(false);
    expect(needsPlateClear(job('printing', 1), undefined, NOW)).toBe(false);
  });

  it('is false for a job that is not printing or paused', () => {
    expect(needsPlateClear(job('queued', 1), printer('1', 'idle', true), NOW)).toBe(false);
  });
});

describe('printersToClear', () => {
  it('lists idle gated printers with nothing of theirs in the queue', () => {
    const ps = [printer('1', 'idle', true), printer('2', 'idle', false), printer('3', 'printing', true)];
    expect(printersToClear(ps, []).map(p => p.id)).toEqual(['1']);
  });

  it('leaves out a printer whose job is starting or still shown as printing (its card covers it)', () => {
    const ps = [printer('1', 'idle', true), printer('2', 'idle', true), printer('3', 'idle', true)];
    const jobs = [job('uploading', 1), job('printing', 2), job('queued', 3)];
    expect(printersToClear(ps, jobs).map(p => p.id)).toEqual(['3']);
  });
});

describe('sortJobs', () => {
  const j = (id: string, status: string, queuePosition: number, estTime: number, createdAt: string) =>
    ({ id, status, queuePosition, estTime, createdAt });
  const jobs = [
    j('a', 'queued', 1, 90, '2026-12-01'),
    j('b', 'queued', 2, 10, '2026-12-03'),
    j('c', 'printing', 9, 500, '2026-11-01'),
    j('d', 'queued', 3, 40, '2026-12-02'),
  ];

  it('sorts a partial WS-only row (no created_at, no estimate) without throwing', () => {
    const partial = { id: 'w', status: 'queued', queuePosition: 4, estTime: NaN, createdAt: undefined as unknown as string };
    for (const key of ['queue', 'shortest', 'longest', 'newest'] as const) {
      const out = sortJobs([...jobs, partial], key);
      expect(out).toHaveLength(5);
      expect(out.map(x => x.id)).toContain('w');
    }
    const newest = sortJobs([...jobs, partial], 'newest');
    expect(newest[newest.length - 1]!.id).toBe('w');      // unknown age sorts last among the waiting
    expect(sortJobs([...jobs, partial], 'shortest')[1]!.id).toBe('w');        // no estimate counts as 0
  });

  it('keeps running work first whatever the key', () => {
    for (const key of ['queue', 'shortest', 'longest', 'newest'] as const) {
      expect(sortJobs(jobs, key)[0]!.id).toBe('c');
    }
  });

  it('orders the waiting group by the chosen key', () => {
    expect(sortJobs(jobs, 'queue').map(x => x.id)).toEqual(['c', 'a', 'b', 'd']);
    expect(sortJobs(jobs, 'shortest').map(x => x.id)).toEqual(['c', 'b', 'd', 'a']);
    expect(sortJobs(jobs, 'longest').map(x => x.id)).toEqual(['c', 'a', 'd', 'b']);
    expect(sortJobs(jobs, 'newest').map(x => x.id)).toEqual(['c', 'b', 'd', 'a']);
  });

  it('does not mutate its input', () => {
    const before = jobs.map(x => x.id);
    sortJobs(jobs, 'longest');
    expect(jobs.map(x => x.id)).toEqual(before);
  });
});
