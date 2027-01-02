import { useCallback, useSyncExternalStore } from 'react';

/** The last answer of a poll: null until the first one. `failed` = the latest attempt didn't get an answer (the old one is kept). */
export interface PollState<T> { data: T | null; failed: boolean }

/** A status several parts of the page show at once, asked for once per interval however many show it. Polling runs only while
 *  something is mounted that uses it; the first user after a pause starts from "not known yet" and asks straight away. */
export function sharedPoll<T>(load: () => Promise<T>, intervalMs: number) {
  const NOTHING: PollState<T> = { data: null, failed: false };
  let state = NOTHING;
  let timer: ReturnType<typeof setInterval> | null = null;
  let latest = 0;                         // a slow old answer never overwrites a newer one
  const listeners = new Set<() => void>();

  const emit = (next: PollState<T>) => { state = next; listeners.forEach(l => l()); };

  function refresh() {
    const mine = ++latest;
    load().then(
      data => { if (mine === latest) emit({ data, failed: false }); },
      () => { if (mine === latest) emit({ data: state.data, failed: true }); },
    );
  }

  function subscribe(l: () => void) {
    listeners.add(l);
    if (timer === null) {
      timer = setInterval(refresh, intervalMs);
      refresh();
    }
    return () => {
      listeners.delete(l);
      if (listeners.size > 0 || timer === null) return;
      clearInterval(timer);
      timer = null;
      latest++;                           // drop an answer still on its way
      state = NOTHING;
    };
  }

  /** `enabled: false` neither polls nor reports anything. */
  function usePoll(enabled = true): PollState<T> {
    const sub = useCallback((l: () => void) => (enabled ? subscribe(l) : () => {}), [enabled]);
    return useSyncExternalStore(sub, () => (enabled ? state : NOTHING));
  }

  return { usePoll, refresh };
}
