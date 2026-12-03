// The brands are type-level only, so the guard is `tsc -b` (npm run build): each `@ts-expect-error` below fails the build if the
// brand stops distinguishing the ID kinds (e.g. the generator stops emitting them, or a field falls back to `number`).
import { describe, expect, it } from 'vitest';
import type { Schemas } from './schemaTypes';
import { asJobId, asPrinterId, type JobId, type PrinterId } from './ids';
import { cancelJob } from './queue';

describe('branded ids', () => {
  it('are plain numbers at runtime', () => {
    expect(asPrinterId(7)).toBe(7);
    expect(JSON.stringify({ id: asJobId(3) })).toBe('{"id":3}');
  });

  it('keep ID kinds apart at compile time', () => {
    const printer = asPrinterId(1);
    const job = asJobId(1);
    const takesPrinter = (_id: PrinterId) => undefined;
    // @ts-expect-error a JobId is not a PrinterId
    takesPrinter(job);
    // @ts-expect-error a raw number is not a PrinterId
    takesPrinter(1);
    takesPrinter(printer);
    // @ts-expect-error API functions take a JobId, not a PrinterId (never called: it would hit the network)
    const cancelWrong = () => cancelJob(printer);
    // generated response fields carry the brand (type-checked only: never called)
    const idOf = (out: Schemas['JobOut']): JobId => out.id;
    // @ts-expect-error JobOut.id is a JobId, not a PrinterId
    const wrongIdOf = (out: Schemas['JobOut']): PrinterId => out.id;
    expect([idOf, wrongIdOf, cancelWrong]).toHaveLength(3);
  });
});
