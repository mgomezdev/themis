import { useCallback, useEffect, useRef, useState } from 'react';

// One way to load server data into a screen: every list hook is built on `useResource`, so each one reports
// loading / ready / error the same way and a screen can tell "nothing here" from "the server didn't answer".

export type LoadStatus = 'loading' | 'ready' | 'error';

export interface Resource<T> {
  data: T;
  /** Local patch (e.g. a WebSocket frame merged over the rows) without a refetch. One made as a function while a request is
   *  in flight is applied again over its answer, which the server may have read before the change. */
  setData: React.Dispatch<React.SetStateAction<T>>;
  /** `loading` only until the first answer; a failed refetch after that is `error` with the last data kept. */
  status: LoadStatus;
  error: string | null;
  refetch: () => void;
}

const RESYNC_EVENT = 'themis:resync';

/** Ask every mounted resource to refetch (the topbar "Resync" button). */
export function requestResync(): void {
  window.dispatchEvent(new Event(RESYNC_EVENT));
}

function message(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

/**
 * Loads `load()` on mount, whenever a value in `deps` changes, on `refetch()` and on `requestResync()`.
 * A response that arrives after a newer request started (or after unmount) is dropped, so a slow old answer can
 * never overwrite a newer one. The same holds for a live frame: a patch made through `setData` while a request is in flight
 * is replayed over that request's answer.
 * `status` is `loading` only until the first answer: a later reload (deps change, refetch) keeps `ready` and the old data on
 * screen until the new answer replaces it, as the hand-rolled hooks did.
 */
export function useResource<T>(load: () => Promise<T>, initial: T, deps: readonly unknown[] = []): Resource<T> {
  const [data, setState] = useState<T>(initial);
  const inFlight = useRef<((prev: T) => T)[] | null>(null);      // patches made since the current request started; null = none running
  const setData = useCallback((update: React.SetStateAction<T>) => {
    if (typeof update === 'function') inFlight.current?.push(update as (prev: T) => T);
    setState(update);
  }, []);
  const [status, setStatus] = useState<LoadStatus>('loading');
  const [error, setError] = useState<string | null>(null);
  const [tick, setTick] = useState(0);
  const refetch = useCallback(() => setTick(t => t + 1), []);
  const loadRef = useRef(load);
  loadRef.current = load;

  useEffect(() => {
    let current = true;
    const patches: ((prev: T) => T)[] = [];
    inFlight.current = patches;
    loadRef.current().then(
      d => {
        if (!current) return;
        inFlight.current = null;
        setState(patches.reduce((rows, patch) => patch(rows), d));
        setError(null); setStatus('ready');
      },
      (err: unknown) => {
        if (!current) return;
        inFlight.current = null;
        console.error(err);
        setError(message(err));
        setStatus('error');
      },
    );
    return () => { current = false; };
    // `deps` is the caller's list of inputs to `load`; `load` itself is read through a ref.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tick, ...deps]);

  useEffect(() => {
    window.addEventListener(RESYNC_EVENT, refetch);
    return () => window.removeEventListener(RESYNC_EVENT, refetch);
  }, [refetch]);

  return { data, setData, status, error, refetch };
}
