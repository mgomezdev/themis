import { act, renderHook, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { sharedPoll } from './sharedPoll';

describe('sharedPoll', () => {
  it('asks once for every user of it, and again after all of them are gone', async () => {
    const load = vi.fn(() => Promise.resolve('up'));
    const { usePoll } = sharedPoll(load, 60_000);
    const a = renderHook(() => usePoll());
    const b = renderHook(() => usePoll());
    await waitFor(() => expect(a.result.current.data).toBe('up'));
    expect(b.result.current.data).toBe('up');
    expect(load).toHaveBeenCalledTimes(1);

    a.unmount(); b.unmount();
    const c = renderHook(() => usePoll());
    expect(c.result.current.data).toBeNull();
    await waitFor(() => expect(c.result.current.data).toBe('up'));
    expect(load).toHaveBeenCalledTimes(2);
  });

  it('keeps the last answer when a later poll fails, and says it failed', async () => {
    const load = vi.fn<() => Promise<string>>().mockResolvedValueOnce('up').mockRejectedValueOnce(new Error('down'));
    const { usePoll, refresh } = sharedPoll(load, 60_000);
    const { result } = renderHook(() => usePoll());
    await waitFor(() => expect(result.current.data).toBe('up'));
    act(refresh);
    await waitFor(() => expect(result.current.failed).toBe(true));
    expect(result.current.data).toBe('up');
  });

  it('ignores a slow old answer that arrives after a newer one', async () => {
    const answers: ((v: string) => void)[] = [];
    const { usePoll, refresh } = sharedPoll(() => new Promise<string>(r => answers.push(r)), 60_000);
    const { result } = renderHook(() => usePoll());
    act(refresh);
    await act(() => { answers[1]!('new'); return Promise.resolve(); });
    await act(() => { answers[0]!('old'); return Promise.resolve(); });
    expect(result.current.data).toBe('new');
  });

  it('neither asks nor reports while disabled', () => {
    const load = vi.fn(() => Promise.resolve('up'));
    const { usePoll } = sharedPoll(load, 60_000);
    const { result } = renderHook(() => usePoll(false));
    expect(result.current).toEqual({ data: null, failed: false });
    expect(load).not.toHaveBeenCalled();
  });
});
