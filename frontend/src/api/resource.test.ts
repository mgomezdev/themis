import { describe, it, expect, vi } from 'vitest';
import { renderHook, act, waitFor } from '@testing-library/react';
import { useResource, requestResync } from './resource';

function deferred<T>() {
  let resolve!: (v: T) => void;
  let reject!: (e: unknown) => void;
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}

describe('useResource', () => {
  it('is loading until the first answer, then ready with the data', async () => {
    const d = deferred<number[]>();
    const { result } = renderHook(() => useResource(() => d.promise, []));
    expect(result.current.status).toBe('loading');
    expect(result.current.data).toEqual([]);
    await act(async () => { d.resolve([1, 2]); await d.promise; });
    expect(result.current.status).toBe('ready');
    expect(result.current.data).toEqual([1, 2]);
    expect(result.current.error).toBeNull();
  });

  it('reports a failed load as error with its message, not as empty data', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    const { result } = renderHook(() => useResource(() => Promise.reject(new Error('502 Bad Gateway')), [] as number[]));
    await waitFor(() => expect(result.current.status).toBe('error'));
    expect(result.current.error).toBe('502 Bad Gateway');
  });

  it('keeps the last data when a refetch fails, and recovers on the next success', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    const load = vi.fn<() => Promise<number[]>>()
      .mockResolvedValueOnce([1])
      .mockRejectedValueOnce(new Error('down'))
      .mockResolvedValueOnce([2]);
    const { result } = renderHook(() => useResource(load, []));
    await waitFor(() => expect(result.current.status).toBe('ready'));
    act(() => result.current.refetch());
    await waitFor(() => expect(result.current.status).toBe('error'));
    expect(result.current.data).toEqual([1]);
    act(() => result.current.refetch());
    await waitFor(() => expect(result.current.status).toBe('ready'));
    expect(result.current.data).toEqual([2]);
    expect(result.current.error).toBeNull();
  });

  it('drops a slow older answer that lands after a newer one', async () => {
    const first = deferred<string>();
    const second = deferred<string>();
    const load = vi.fn<() => Promise<string>>()
      .mockReturnValueOnce(first.promise)
      .mockReturnValueOnce(second.promise);
    const { result } = renderHook(() => useResource(load, ''));
    act(() => result.current.refetch());
    await act(async () => { second.resolve('new'); await second.promise; });
    await act(async () => { first.resolve('old'); await first.promise; });
    expect(result.current.data).toBe('new');
  });

  it('reloads when a dep changes', async () => {
    const load = vi.fn((q: string) => Promise.resolve(q.toUpperCase()));
    const { result, rerender } = renderHook(({ q }) => useResource(() => load(q), '', [q]), { initialProps: { q: 'a' } });
    await waitFor(() => expect(result.current.data).toBe('A'));
    rerender({ q: 'b' });
    await waitFor(() => expect(result.current.data).toBe('B'));
    expect(load).toHaveBeenCalledTimes(2);
  });

  it('refetches every mounted resource on requestResync()', async () => {
    const a = vi.fn(() => Promise.resolve(1));
    const b = vi.fn(() => Promise.resolve(2));
    renderHook(() => useResource(a, 0));
    renderHook(() => useResource(b, 0));
    await waitFor(() => expect(a).toHaveBeenCalledTimes(1));
    act(() => requestResync());
    await waitFor(() => expect(a).toHaveBeenCalledTimes(2));
    expect(b).toHaveBeenCalledTimes(2);
  });

  it('stops listening for resync after unmount', async () => {
    const load = vi.fn(() => Promise.resolve(1));
    const { unmount } = renderHook(() => useResource(load, 0));
    await waitFor(() => expect(load).toHaveBeenCalledTimes(1));
    unmount();
    act(() => requestResync());
    expect(load).toHaveBeenCalledTimes(1);
  });
});

describe('useResource: a live patch made while a request is in flight', () => {
  it('is applied over the answer, which the server may have read before the change', async () => {
    const d = deferred<{ id: number; status: string; name?: string }[]>();
    const { result } = renderHook(() => useResource(() => d.promise, [] as { id: number; status: string; name?: string }[]));
    act(() => result.current.setData(prev => prev.map(r => (r.id === 1 ? { ...r, status: 'printing' } : r))));

    await act(async () => { d.resolve([{ id: 1, status: 'queued', name: 'A' }]); await d.promise; });

    expect(result.current.data).toEqual([{ id: 1, status: 'printing', name: 'A' }]);
  });

  it('is not carried into a request that starts after it', async () => {
    const load = vi.fn<() => Promise<number[]>>().mockResolvedValueOnce([1]).mockResolvedValueOnce([5]);
    const { result } = renderHook(() => useResource(load, [] as number[]));
    await waitFor(() => expect(result.current.data).toEqual([1]));
    act(() => result.current.setData(prev => [...prev, 2]));
    act(() => result.current.refetch());
    await waitFor(() => expect(result.current.data).toEqual([5]));
  });
});
