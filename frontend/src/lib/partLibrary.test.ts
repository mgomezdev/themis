// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { asFileId, asPartId } from '../api/ids';
import type { PartFile, PartLine } from '../api/parts';
import { addedMessage, canChoose, fileLabel, matchesPart, mustChoose, partSummary, picksFor } from './partLibrary';

const file = (id: number, extra: Partial<PartFile> = {}): PartFile => ({
  file_id: asFileId(id), filename: `f${id}.stl`, folder: '/', kind: 'stl', missing: false, is_default: false, thumbnail_url: null,
  targets: [{ target_kind: 'file', target_ref: null, target_label: null }], ...extra,
});
const choice = (id: number, usable = true) => ({ file_id: asFileId(id), filename: `f${id}.stl`, folder: '/', kind: 'stl' as const, is_default: false, usable, items: [] });
const line = (extra: Partial<PartLine> = {}): PartLine => ({
  part_id: asPartId(1), name: 'Lid', kind: 'printed', quantity: 1, unit_cost: null, file_id: null, files: [], ...extra,
});

describe('partSummary', () => {
  const p = { kind: 'printed' as const, files: [] as PartFile[], components: [], supplier: null, part_number: null };
  it.each([
    ['no file', p, 'No file yet'],
    ['one file', { ...p, files: [file(1)] }, 'f1.stl'],
    ['a default', { ...p, files: [file(1), file(2, { is_default: true })] }, '2 files, uses f2.stl'],
    ['no default', { ...p, files: [file(1), file(2)] }, '2 files, no default'],
    ['purchased', { ...p, kind: 'purchased' as const, supplier: 'Bolt Co', part_number: 'M3x8' }, 'Bolt Co · M3x8'],
    ['purchased, nothing known', { ...p, kind: 'purchased' as const }, 'Bought in'],
    ['empty assembly', { ...p, kind: 'assembly' as const }, 'No parts yet'],
    ['assembly', { ...p, kind: 'assembly' as const, components: [{ id: asPartId(2), name: 'Lid', kind: 'printed' as const, quantity: 4 }] }, '1 part'],
  ])('%s', (_, part, text) => expect(partSummary(part)).toBe(text));
});

it('labels a file with the pieces of it that are the part', () => {
  expect(fileLabel(file(1))).toBe('f1.stl');
  expect(fileLabel(file(1, { filename: 'kit.3mf', targets: ['a', 'b'].map(x => ({ target_kind: '3mf_object', target_ref: x, target_label: `lid_${x}` })) })))
    .toBe('kit.3mf · lid_a, lid_b');
});

it('finds a part by name, number or supplier', () => {
  const p = { name: 'Cap screw', part_number: 'M3x8', supplier: 'Bolt Co' };
  expect(['', ' SCREW ', 'm3', 'bolt'].map(q => matchesPart(p, q))).toEqual([true, true, true, true]);
  expect(matchesPart(p, 'nut')).toBe(false);
});

describe('which file a line uses', () => {
  const [one, two, broken] = [choice(1), choice(2), choice(3, false)];
  it('asks only when several usable files are left without a default', () => {
    expect(mustChoose(line({ files: [one, two] }))).toBe(true);
    expect(mustChoose(line({ files: [one, two], file_id: asFileId(2) }))).toBe(false);
    expect(mustChoose(line({ files: [broken] }))).toBe(false);
    expect(mustChoose(line({ files: [broken, one], file_id: asFileId(1) }))).toBe(false);
    expect(canChoose(line({ files: [one, two], file_id: asFileId(2) }))).toBe(true);
    expect(canChoose(line({ files: [broken, one], file_id: asFileId(1) }))).toBe(false);
    expect(mustChoose(line({ files: [broken, one] }))).toBe(true);                    // the default is away: one may be an old version
    expect(canChoose(line({ files: [broken, one] }))).toBe(true);
  });

  it('takes the person\'s choice over the default', () => {
    const lines = [line({ files: [one, two], file_id: asFileId(2) }), line({ part_id: asPartId(9), files: [one], file_id: asFileId(1) })];
    expect(picksFor(lines, new Map([[asPartId(1), asFileId(1)]])).map(p => p.fileId)).toEqual([1, 1]);
    expect(picksFor(lines, new Map()).map(p => p.fileId)).toEqual([2, 1]);
  });
});

describe('addedMessage', () => {
  it('counts what to print and buy, and names what has no file', () => {
    expect(addedMessage('Lamp', [
      { line: line(), fileId: asFileId(1) }, { line: line({ kind: 'purchased', name: 'Screw', quantity: 4 }), fileId: null }, { line: line({ name: 'Shade' }), fileId: null },
    ])).toBe('Added Lamp: 1 to print, 4 to buy. No file yet for Shade: listed under Non-printed parts in Details until there is one.');
    expect(addedMessage('Lid', [{ line: line(), fileId: asFileId(1) }])).toBe('Added Lid: 1 to print.');
  });
  it('says so when an assembly is empty', () => {
    expect(addedMessage('Lamp', [])).toBe('Lamp has no parts yet, so nothing was added. Add them in the part library.');
  });
});
