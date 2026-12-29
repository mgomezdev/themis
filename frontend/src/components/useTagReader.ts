import { useEffect, useRef, useState } from 'react';

interface TagReading extends Event { serialNumber: string }
interface TagReader extends EventTarget { scan(options?: { signal?: AbortSignal }): Promise<void> }

declare global {
  interface Window { NDEFReader?: new () => TagReader }
}

/** True where a page may read NFC tags: Chrome on Android, over https (browsers hide the reader everywhere else). */
export const tagScanSupported = () => typeof window !== 'undefined' && !!window.NDEFReader;

const UNREADABLE = 'The browser can’t read this tag. Tags with a maker’s own protection (Bambu Lab, Snapmaker) don’t work here; scan the QR code or pick the spool instead.';

function startProblem(e: unknown): string {
  const name = e instanceof Error ? e.name : '';
  if (name === 'NotAllowedError') return 'Reading NFC tags was not allowed. Allow NFC for this site in the browser, then try again.';
  if (name === 'NotSupportedError') return 'This device has no NFC reader.';
  if (name === 'NotReadableError') return 'NFC is off or in use. Turn it on in the phone’s settings, then try again.';
  return 'Could not start reading NFC tags.';
}

/** Reads NFC tags while mounted; `onTag` gets the serial number of every tag held to the phone. Mount it from a tap: the first
 *  use asks for permission. `error` is set when reading can't start, or for the last tag when it could not be read. */
export function useTagReader(onTag: (uid: string) => void): { error: string | null } {
  const [error, setError] = useState<string | null>(null);
  const onTagRef = useRef(onTag);
  onTagRef.current = onTag;

  useEffect(() => {
    if (!window.NDEFReader) return;
    const stop = new AbortController();
    const reader = new window.NDEFReader();
    reader.addEventListener('reading', e => {
      const uid = (e as TagReading).serialNumber;
      setError(uid ? null : UNREADABLE);
      if (uid) onTagRef.current(uid);
    }, { signal: stop.signal });
    reader.addEventListener('readingerror', () => setError(UNREADABLE), { signal: stop.signal });
    reader.scan({ signal: stop.signal }).catch((e: unknown) => { if (!stop.signal.aborted) setError(startProblem(e)); });
    return () => stop.abort();
  }, []);

  return { error };
}
