import { act } from '@testing-library/react';
import { vi } from 'vitest';

/** A phone with an NFC reader: `window.NDEFReader` whose tags are held to it by the test. `failWith` makes starting it fail. */
export function stubNfc(failWith?: { name: string }) {
  const active = new Set<EventTarget>();
  class FakeReader extends EventTarget {
    scan({ signal }: { signal?: AbortSignal } = {}): Promise<void> {
      if (failWith) return Promise.reject(Object.assign(new Error('nope'), failWith));
      active.add(this);
      signal?.addEventListener('abort', () => active.delete(this));
      return Promise.resolve();
    }
  }
  vi.stubGlobal('NDEFReader', FakeReader);
  const fire = (event: () => Event) => act(() => { active.forEach(r => r.dispatchEvent(event())); return Promise.resolve(); });
  return {
    /** Readers still listening (0 = released). */
    listening: () => active.size,
    tap: (serialNumber: string) => fire(() => Object.assign(new Event('reading'), { serialNumber })),
    tapUnreadable: () => fire(() => new Event('readingerror')),
  };
}
