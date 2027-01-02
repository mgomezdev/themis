// @vitest-environment node
// The brands are type-level only, so the guard is `tsc -b` (npm run build): each `@ts-expect-error` below fails the build if the
// brand stops distinguishing the ID kinds (e.g. the generator stops emitting them, or a field falls back to `number`).
import { describe, expect, it } from 'vitest';
import type { Schemas } from './schemaTypes';
import { asGroupId, asJobId, asPrinterId, asProjectItemId, asTagId, type GroupId, type JobId, parsePositiveId, type PrinterId, type ProjectItemId } from './ids';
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

  it('brand the remaining id kinds (group, project item, tag) apart', () => {
    // @ts-expect-error a raw number is not a GroupId
    const rawGroup: GroupId = 1;
    // @ts-expect-error a GroupId is not a ProjectItemId
    const wrongItem: ProjectItemId = asGroupId(1);
    // generated response fields carry the brand (type-checked only: never called)
    const itemIdOf = (out: Schemas['ProjectItemOut']): ProjectItemId => out.id;
    // @ts-expect-error TagOut.id is a TagId, not a GroupId
    const wrongTag = (out: Schemas['TagOut']): GroupId => out.id;
    expect([rawGroup, wrongItem, itemIdOf, wrongTag, asProjectItemId(2), asTagId(3)]).toHaveLength(6);
  });
});

describe('parsePositiveId', () => {
  it.each([['7', 7], ['0', null], ['-1', null], ['12abc', null], ['1.5', null], ['', null], [undefined, null], ['99999999999999999999', null]])(
    '%s reads as %s', (text, id) => { expect(parsePositiveId(text)).toBe(id); });
});
