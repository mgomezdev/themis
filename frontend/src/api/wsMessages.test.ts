// @vitest-environment node
// The /ws frame types are generated from the backend models; `tsc -b` (npm run build) is the guard for the `@ts-expect-error` lines:
// they fail the build if the generated union stops narrowing `data` by `type`.
import { describe, expect, it } from 'vitest';
import { asJobId, asPrinterId } from './ids';
import { parseWsMessage, type WsMessage } from './wsMessages';

const frame = (m: unknown) => new MessageEvent('message', { data: JSON.stringify(m) });

describe('parseWsMessage', () => {
  it('returns the frame the server sent', () => {
    expect(parseWsMessage(frame({ type: 'job_updated', data: { job_id: 4 } }))).toEqual({ type: 'job_updated', data: { job_id: 4 } });
    expect(parseWsMessage(frame({ type: 'queue_update', data: [] }))).toEqual({ type: 'queue_update', data: [] });
  });

  it.each([
    ['not JSON', new MessageEvent('message', { data: 'nope' })],
    ['a non-string payload', new MessageEvent('message', { data: new ArrayBuffer(2) })],
    ['null', frame(null)],
    ['a number', frame(3)],
    ['an array', frame([])],
    ['no type', frame({ data: {} })],
    ['a non-string type', frame({ type: 4, data: {} })],
    ['no data', frame({ type: 'job_updated' })],
    ['null data', frame({ type: 'job_updated', data: null })],
    ['string data', frame({ type: 'job_updated', data: 'x' })],
  ])('returns null for %s', (_name, event) => {
    expect(parseWsMessage(event)).toBeNull();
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
    // a sweep-all alarm acknowledgement has no printer
    const all: WsMessage = { type: 'alarms_changed', data: { printer_id: null } };
    expect(all.data).toEqual({ printer_id: null });
  });
});
