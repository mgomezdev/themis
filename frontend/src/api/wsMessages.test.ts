// The /ws frame types are generated from the backend models; `tsc -b` (npm run build) is the guard for the `@ts-expect-error` lines:
// they fail the build if the generated union stops narrowing `data` by `type`.
import { describe, expect, it } from 'vitest';
import { asJobId, asPrinterId } from './ids';
import { parseWsMessage, type WsMessage } from './wsMessages';

const frame = (m: unknown) => new MessageEvent('message', { data: JSON.stringify(m) });

describe('parseWsMessage', () => {
  it('returns the frame the server sent', () => {
    const m = parseWsMessage(frame({ type: 'job_updated', data: { job_id: 4 } }));
    expect(m).toEqual({ type: 'job_updated', data: { job_id: 4 } });
  });

  it('throws on a frame that is not JSON, for callers to ignore', () => {
    expect(() => parseWsMessage(new MessageEvent('message', { data: 'nope' }))).toThrow();
  });

  it('narrows data by type, with branded ids', () => {
    const idOf = (m: WsMessage): number | null => {
      if (m.type === 'job_update') return m.data.id;
      if (m.type === 'plate_clear_required') return m.data.printer_id;
      return null;
    };
    expect(idOf({ type: 'job_update', data: { id: asJobId(1), status: 'queued', assigned_printer_id: null, queue_position: 1, project_id: null } })).toBe(1);
    const wrong: WsMessage = {
      type: 'job_updated',
      // @ts-expect-error a PrinterId is not the JobId a job_updated frame carries
      data: { job_id: asPrinterId(1) },
    };
    expect(wrong.type).toBe('job_updated');
  });
});
