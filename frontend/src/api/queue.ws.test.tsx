import { describe, it, expect, vi, afterEach } from 'vitest';
import { renderHook, waitFor, act } from '@testing-library/react';
import { jsonResponse } from '../test/fetchStub';

const live = vi.hoisted(() => ({ onMessage: null as null | ((e: MessageEvent) => void) }));
vi.mock('./client', async importOriginal => ({
  ...(await importOriginal<typeof import('./client')>()),
  openLiveSocket: (onMessage: (e: MessageEvent) => void) => { live.onMessage = onMessage; return () => {}; },
}));

import { useQueue, mergeJobFrame } from './queue';
import type { ApiJob } from './queue';

const HOURS_AGO = '2026-01-01T00:00:00+00:00';
const row = { id: 4, status: 'queued', assigned_printer_id: null, queue_position: 1, updated_at: HOURS_AGO, created_at: HOURS_AGO } as unknown as ApiJob;
const send = (msg: unknown) => act(() => live.onMessage?.(new MessageEvent('message', { data: JSON.stringify(msg) })));

afterEach(() => { vi.unstubAllGlobals(); live.onMessage = null; });

describe('useQueue WS merge stamps a status change', () => {
  it('a job_update that changes status restarts updated_at, so the start grace window is not skipped', async () => {
    vi.stubGlobal('fetch', vi.fn(() => Promise.resolve(jsonResponse([row]))));
    const { result } = renderHook(() => useQueue());
    await waitFor(() => expect(result.current.jobs).toHaveLength(1));
    const before = Date.now();
    send({ type: 'job_update', data: { id: 4, status: 'printing', assigned_printer_id: 2, queue_position: null, project_id: null } });
    const job = result.current.jobs[0]!;
    expect(job.status).toBe('printing');
    expect(Date.parse(job.updated_at)).toBeGreaterThanOrEqual(before);
  });

  it('a queue_update with the same status keeps updated_at', async () => {
    vi.stubGlobal('fetch', vi.fn(() => Promise.resolve(jsonResponse([row]))));
    const { result } = renderHook(() => useQueue());
    await waitFor(() => expect(result.current.jobs).toHaveLength(1));
    send({ type: 'queue_update', data: [{ id: 4, status: 'queued', queue_position: 2 }] });
    expect(result.current.jobs[0]).toMatchObject({ queue_position: 2, updated_at: HOURS_AGO });
  });
});

describe('mergeJobFrame', () => {
  const now = () => 'NOW';
  it('stamps a new row and a changed status, not an unchanged one', () => {
    expect(mergeJobFrame(undefined, { id: row.id, status: 'queued' }, now).updated_at).toBe('NOW');
    expect(mergeJobFrame(row, { status: 'slicing' }, now).updated_at).toBe('NOW');
    expect(mergeJobFrame(row, { queue_position: 3 }, now).updated_at).toBe(HOURS_AGO);
    expect(mergeJobFrame(row, { status: 'queued' }, now).updated_at).toBe(HOURS_AGO);
  });
});
