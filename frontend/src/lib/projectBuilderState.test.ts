// @vitest-environment node
import { describe, expect, it } from 'vitest';
import {
  builderReducer, currentSnapshot, initialBuilderState, isDirty,
  type BuilderAction, type BuilderState,
} from './projectBuilderState';
import { draftSnapshot, type LocalItem, type LocalLink, type LocalPart } from './projectDraft';
import type { Project } from '../api/projects';
import { asCustomerId, asFileId, asGroupId, asPartId, asProjectId, asProjectItemId } from '../api/ids';
import type { PartLine } from '../api/parts';

const item = (localId: string, file_id: number, extra: Partial<LocalItem> = {}): LocalItem => ({
  localId, file_id: asFileId(file_id), file_name: `${file_id}.stl`, quantity: 1, sort_order: 0,
  kind: 'stl', source_ref: null, pack_rule: 'split', group_id: null,
  filament_manufacturer: null, filament_type: null, filament_subtype: null, filament_color: null, ...extra,
});
const link = (localId: string, extra: Partial<LocalLink> = {}): LocalLink => ({ localId, url: '', label: '', ...extra });
const part = (localId: string, extra: Partial<LocalPart> = {}): LocalPart => ({
  localId, name: '', quantity: 1, allocated: false, unitCost: '', ...extra,
});

/** A state with saved rows: items i1 (50), i2 (51, a 3MF plate in group 2), i3 (52); link l1 (70); part p1 (80). */
function savedState(): BuilderState {
  const s = initialBuilderState();
  return {
    ...s,
    draft: {
      ...s.draft, name: 'Shelf',
      items: [
        item('i1', 1, { serverId: asProjectItemId(50) }),
        item('i2', 2, { serverId: asProjectItemId(51), sort_order: 1, kind: '3mf_plate', source_ref: '1', group_id: asGroupId(2) }),
        item('i3', 3, { serverId: asProjectItemId(52), sort_order: 2 }),
      ],
      links: [link('l1', { serverId: 70, url: 'https://x.test', label: 'Spec' })],
      parts: [part('p1', { serverId: 80, name: 'magnet' })],
    },
  };
}
const run = (s: BuilderState, ...actions: BuilderAction[]) => actions.reduce(builderReducer, s);
const ids = (rows: { localId: string }[]) => rows.map(r => r.localId);
const FILE = { id: asFileId(9), original_filename: 'New.stl', kind: 'stl' as const };

const PROJECT = {
  id: asProjectId(7), name: 'Gridfinity', customer: '', order_type: 'internal', on_hold: false, due_date: null, notes: null,
  price: null, customer_id: null, customer_name: null, stage: 'draft',
  items: [{ id: 50, project_id: asProjectId(7), file_id: asFileId(1), file_name: '1.stl', quantity: 2, quantity_completed: 1, quantity_failed: 0,
            filament_manufacturer: null, filament_type: null, filament_subtype: null, filament_color: null, sort_order: 0,
            kind: 'stl', source_ref: null, pack_rule: 'split', group_id: 1 }],
  links: [], parts: [],
} as unknown as Project;

describe('initialBuilderState', () => {
  it('is an empty internal project', () => {
    const s = initialBuilderState();
    expect(s.draft).toMatchObject({ name: '', orderType: 'internal', customerId: null, items: [], links: [], parts: [] });
    expect(s).toMatchObject({ cleanSnap: '', lastRemoved: null, isDraftStage: false, deleted: { itemIds: [], linkIds: [], partIds: [] } });
  });

  it('pre-links a customer account as a customer project', () => {
    expect(initialBuilderState(asCustomerId(3)).draft).toMatchObject({ customerId: 3, orderType: 'customer' });
  });
});

describe('isDirty / currentSnapshot', () => {
  it('is always true for a new project', () => {
    expect(isDirty(initialBuilderState(), false)).toBe(true);
  });

  it('is false for a saved project until it has loaded', () => {
    expect(isDirty(initialBuilderState(), true)).toBe(false);
  });

  it('compares a saved project\'s draft with its baseline', () => {
    const s = run(initialBuilderState(), { type: 'loaded', project: PROJECT });
    expect(isDirty(s, true)).toBe(false);
    expect(isDirty(run(s, { type: 'setFields', fields: { notes: 'x' } }), true)).toBe(true);
    expect(isDirty(run(s, { type: 'setFields', fields: { notes: 'x' } }, { type: 'setFields', fields: { notes: '' } }), true)).toBe(false);
  });

  it('counts pending item deletes', () => {
    const s = run(savedState(), { type: 'removeItems', localIds: ['i1'] });
    expect(currentSnapshot(s)).toBe(draftSnapshot(s.draft, [50]));
  });
});

describe('loaded', () => {
  it('replaces the draft, baseline, deletions and undo, and keeps the server view', () => {
    const before = run(savedState(), { type: 'remove', kind: 'link', localId: 'l1' });
    const s = run(before, { type: 'loaded', project: PROJECT });
    expect(s.draft.name).toBe('Gridfinity');
    expect(s.draft.items[0]).toMatchObject({ serverId: asProjectItemId(50), group_id: 1 });
    expect(s.cleanSnap).toBe(draftSnapshot(s.draft));
    expect(s.deleted).toEqual({ itemIds: [], linkIds: [], partIds: [] });
    expect(s.lastRemoved).toBeNull();
    expect(s.isDraftStage).toBe(true);
    expect(s.serverItems.get(50)?.quantity_completed).toBe(1);
  });

  it('is not a draft stage for any other stage, and promoting clears it', () => {
    expect(run(initialBuilderState(), { type: 'loaded', project: { ...PROJECT, stage: 'planning' } }).isDraftStage).toBe(false);
    expect(run(initialBuilderState(), { type: 'loaded', project: PROJECT }, { type: 'promoted' }).isDraftStage).toBe(false);
  });
});

describe('header fields', () => {
  it('sets fields without touching the rest', () => {
    const s0 = savedState();
    const s = run(s0, { type: 'setFields', fields: { notes: 'rush', onHold: true } });
    expect(s.draft).toMatchObject({ name: 'Shelf', notes: 'rush', onHold: true });
    expect(s.draft.items).toBe(s0.draft.items);
    expect(s.deleted).toBe(s0.deleted);
  });
});

describe('addFile', () => {
  it('adds a new last row in the given group with no filament ask', () => {
    const s = run(savedState(), { type: 'addFile', file: FILE, groupId: asGroupId(2), defaultGroupId: asGroupId(1) });
    expect(s.draft.items).toHaveLength(4);
    expect(s.draft.items[3]).toEqual({
      localId: expect.any(String) as string, file_id: asFileId(9), file_name: 'New.stl', quantity: 1, sort_order: 3, group_id: 2,
      kind: 'stl', source_ref: null, pack_rule: 'split',
      filament_manufacturer: null, filament_type: null, filament_subtype: null, filament_color: null,
    });
  });

  it.each([
    ['3mf', { kind: '3mf_plate', source_ref: '1', pack_rule: 'split' }],
    ['gcode', { kind: 'gcode', source_ref: '1', pack_rule: 'locked' }],
  ] as const)('takes a %s file\'s source and rule from its kind', (kind, expected) => {
    const s = run(savedState(), { type: 'addFile', file: { ...FILE, kind }, groupId: null, defaultGroupId: asGroupId(1) });
    expect(s.draft.items[3]).toMatchObject(expected);
  });

  it('bumps an STL already in the same group instead of adding it again', () => {
    const s = run(savedState(), { type: 'addFile', file: { ...FILE, id: asFileId(3) }, groupId: null, defaultGroupId: asGroupId(1) });
    expect(s.draft.items.map(i => i.quantity)).toEqual([1, 1, 2]);
  });

  it('treats the Default Group by id and as null alike', () => {
    const s = run(savedState(), { type: 'addFile', file: { ...FILE, id: asFileId(3) }, groupId: asGroupId(1), defaultGroupId: asGroupId(1) });
    expect(s.draft.items.map(i => i.quantity)).toEqual([1, 1, 2]);
  });

  it('adds a new row for the same STL in another group', () => {
    const s = run(savedState(), { type: 'addFile', file: { ...FILE, id: asFileId(3) }, groupId: asGroupId(2), defaultGroupId: asGroupId(1) });
    expect(s.draft.items).toHaveLength(4);
    expect(s.draft.items[2]!.quantity).toBe(1);
  });

  it('always adds a 3MF or gcode pick as its own row', () => {
    const s = run(savedState(), { type: 'addFile', file: { id: asFileId(2), original_filename: '2.3mf', kind: '3mf' }, groupId: asGroupId(2), defaultGroupId: asGroupId(1) });
    expect(s.draft.items).toHaveLength(4);
  });
});

const line = (id: number, extra: Partial<PartLine> = {}): PartLine => ({
  part_id: asPartId(id), name: `Part ${id}`, kind: 'printed', quantity: 1, unit_cost: null, file_id: null, files: [], ...extra,
});
/** A printed part made of `refs` objects of kit.3mf (file 9). */
const fromKit = (id: number, refs: string[], quantity = 1) => line(id, { quantity, file_id: asFileId(9), files: [{
  file_id: asFileId(9), filename: 'kit.3mf', folder: '/', kind: '3mf', is_default: true, usable: true,
  items: refs.map(ref => ({ kind: '3mf_object' as const, source_ref: ref, label: ref })),
}] });
const add = (lines: PartLine[], extra: Partial<Extract<BuilderAction, { type: 'addLibraryPart' }>> = {}): BuilderAction => ({
  type: 'addLibraryPart', picks: lines.map(l => ({ line: l, fileId: l.file_id })), quantity: 1, groupId: null, defaultGroupId: asGroupId(1), ...extra,
});

describe('addLibraryPart', () => {
  it('adds an item for every object that together is the part, times the quantities, in the shown group', () => {
    const s = run(savedState(), add([fromKit(5, ['8', '9'], 2)], { quantity: 3, groupId: asGroupId(2) }));
    expect(s.draft.items.slice(3)).toEqual(['8', '9'].map((ref, i) => ({
      localId: expect.any(String) as string, file_id: 9, file_name: 'kit.3mf', quantity: 6, sort_order: 3 + i, kind: '3mf_object', source_ref: ref,
      pack_rule: 'split', group_id: 2, library_part_id: 5, part_name: 'Part 5',
      filament_manufacturer: null, filament_type: null, filament_subtype: null, filament_color: null,
    })));
    expect(new Set(ids(s.draft.items)).size).toBe(5);
  });

  it('uses the file that was picked, not the one the library suggests', () => {
    const l = fromKit(5, ['8']);
    const both = { ...l, files: [...l.files, { ...l.files[0]!, file_id: asFileId(10), filename: 'other.stl', kind: 'stl' as const, items: [{ kind: 'stl' as const, source_ref: null, label: null }] }] };
    const s = run(initialBuilderState(), { ...add([]), picks: [{ line: both, fileId: asFileId(10) }] } as BuilderAction);
    expect(s.draft.items).toMatchObject([{ file_id: 10, file_name: 'other.stl', kind: 'stl', source_ref: null }]);
  });

  it('lists purchased parts with their cost, and printed parts without a file, as non-printed parts', () => {
    const s = run(initialBuilderState(), add([line(6, { kind: 'purchased', quantity: 4, unit_cost: 0.05 }), line(7)], { quantity: 2 }));
    expect(s.draft.items).toEqual([]);
    expect(s.draft.parts).toMatchObject([
      { name: 'Part 6', quantity: 8, unitCost: '0.05', libraryPartId: 6, needsFile: false, allocated: false },
      { name: 'Part 7', quantity: 2, unitCost: '', libraryPartId: 7, needsFile: true },
    ]);
  });

  it('adds to the rows already there for the same part and group, but never to a row picked by hand or in another group', () => {
    const lines = [fromKit(5, ['8']), line(6, { kind: 'purchased', quantity: 4 })];
    const twice = run(savedState(), add(lines), add(lines, { groupId: asGroupId(1) }));       // null and the Default Group's id are the same group
    expect(twice.draft.items).toHaveLength(4);
    expect(twice.draft.items[3]).toMatchObject({ quantity: 2 });
    expect(twice.draft.parts.slice(1)).toMatchObject([{ quantity: 8 }]);
    expect(run(twice, add(lines, { groupId: asGroupId(2) })).draft.items).toHaveLength(5);
    const byHand = { ...savedState() };
    byHand.draft = { ...byHand.draft, items: [item('h', 9, { kind: '3mf_object', source_ref: '8' })] };
    expect(run(byHand, add(lines)).draft.items.map(i => i.quantity)).toEqual([1, 1]);
  });

  it('puts items in place of the "no file" row it stands in for, and queues that row\'s delete', () => {
    const s = savedState();
    s.draft.parts = [part('p1', { serverId: 80, name: 'Part 5', needsFile: true, libraryPartId: asPartId(5) }), part('p2', { name: 'glue' })];
    const after = run(s, add([fromKit(5, ['8'])], { quantity: 3, replaces: 'p1' }));
    expect(ids(after.draft.parts)).toEqual(['p2']);
    expect(after.deleted.partIds).toEqual([80]);
    expect(after.draft.items[3]).toMatchObject({ quantity: 3, library_part_id: 5 });
  });

  it('forgets the part when another plate or object is picked for the row, not when only its rule or quantity changes', () => {
    const s = run(initialBuilderState(), add([fromKit(5, ['8'])]));
    const id = s.draft.items[0]!.localId;
    const kept = run(s, { type: 'updateItem', localId: id, patch: { kind: '3mf_object', source_ref: '8', pack_rule: 'split', quantity: 4 } });
    expect(kept.draft.items[0]).toMatchObject({ library_part_id: 5, part_name: 'Part 5', quantity: 4 });
    expect(run(s, { type: 'updateItem', localId: id, patch: { kind: '3mf_plate', source_ref: '8', pack_rule: 'split' } }).draft.items[0])
      .toMatchObject({ library_part_id: null, part_name: null });
  });
});

describe('item edits', () => {
  it('updates one item by local id', () => {
    const s = run(savedState(), { type: 'updateItem', localId: 'i2', patch: { quantity: 4, source_ref: '2' } });
    expect(s.draft.items.map(i => i.quantity)).toEqual([1, 4, 1]);
    expect(s.draft.items[1]!.source_ref).toBe('2');
  });

  const ASK = { filament_manufacturer: 'Acme', filament_type: 'PLA', filament_subtype: 'silk', filament_color: '#FF0000' };

  it('applies one filament ask to every item, keeping only the ask fields', () => {
    const s = run(savedState(), { type: 'applyFilamentToAll', ask: { ...ASK, extra: 1 } as typeof ASK });
    for (const it of s.draft.items) expect(it).toMatchObject(ASK);
    expect(s.draft.items[0]).not.toHaveProperty('extra');
  });

  it.each<[string, BuilderAction, (it: LocalItem) => unknown, unknown[]]>([
    ['sets the ask of', { type: 'setItemsAsk', localIds: ['i1', 'i3'], ask: ASK }, it => it.filament_type, ['PLA', null, 'PLA']],
    ['moves', { type: 'moveItems', localIds: ['i1', 'i3'], groupId: asGroupId(5) }, it => it.group_id, [5, 2, 5]],
    ['moves to the Default Group', { type: 'moveItems', localIds: ['i2'], groupId: null }, it => it.group_id, [null, null, null]],
    ['sets the quantity of', { type: 'setItemsQuantity', localIds: ['i2'], quantity: 7 }, it => it.quantity, [1, 7, 1]],
  ])('%s only the picked rows', (_what, action, field, expected) => {
    expect(run(savedState(), action).draft.items.map(field)).toEqual(expected);
  });

  it('sets a packing rule only on picked rows whose kind can use it', () => {
    const s = run(savedState(), { type: 'setItemsRule', localIds: ['i1', 'i2'], rule: 'together' });
    expect(s.draft.items.map(i => i.pack_rule)).toEqual(['split', 'together', 'split']);   // an STL can't be 'together'
    expect(run(savedState(), { type: 'setItemsRule', localIds: ['i1', 'i2'], rule: 'solo' }).draft.items.map(i => i.pack_rule))
      .toEqual(['solo', 'solo', 'split']);
  });

  it('moves the items of a group that no longer exists to the Default Group', () => {
    const s = run(savedState(), { type: 'moveItems', localIds: ['i3'], groupId: asGroupId(9) }, { type: 'groupsListed', groupIds: [asGroupId(1), asGroupId(9)] });
    expect(s.draft.items.map(i => i.group_id)).toEqual([null, null, 9]);
  });

  it('leaves the state alone when every group is still there', () => {
    const s0 = savedState();
    expect(run(s0, { type: 'groupsListed', groupIds: [1, 2] })).toBe(s0);
  });
});

describe('links and parts', () => {
  it('adds a blank link and a blank part (quantity 1) with fresh local ids', () => {
    const s = run(savedState(), { type: 'addLink' }, { type: 'addPart' });
    expect(s.draft.links[1]).toEqual({ localId: expect.any(String) as string, url: '', label: '' });
    expect(s.draft.parts[1]).toEqual({ localId: expect.any(String) as string, name: '', quantity: 1, allocated: false, unitCost: '' });
    expect(s.draft.links[1]!.localId).not.toBe(s.draft.parts[1]!.localId);
  });

  it('updates one link or part by local id', () => {
    const s = run(savedState(), { type: 'updateLink', localId: 'l1', patch: { label: 'New' } }, { type: 'updatePart', localId: 'p1', patch: { unitCost: '2' } });
    expect(s.draft.links[0]).toMatchObject({ label: 'New', url: 'https://x.test', serverId: 70 });
    expect(s.draft.parts[0]).toMatchObject({ unitCost: '2', name: 'magnet', serverId: 80 });
  });
});

describe('remove / undo', () => {
  it('removes several items at once, queues their deletes, and undo restores each in place', () => {
    const s0 = savedState();
    const s = run(s0, { type: 'removeItems', localIds: ['i1', 'i3'] });
    expect(ids(s.draft.items)).toEqual(['i2']);
    expect(s.deleted.itemIds).toEqual([50, 52]);
    expect(s.lastRemoved).toMatchObject({ kind: 'item', label: '2 items' });
    const back = run(s, { type: 'undo' });
    expect(back.draft.items).toEqual(s0.draft.items);
    expect(back.deleted.itemIds).toEqual([]);
    expect(back.lastRemoved).toBeNull();
  });

  it('restores adjacent removed items in their original order', () => {
    const s0 = savedState();
    const s = run(s0, { type: 'removeItems', localIds: ['i1', 'i2'] }, { type: 'undo' });
    expect(ids(s.draft.items)).toEqual(['i1', 'i2', 'i3']);
  });

  it('labels a single removed item by its file name', () => {
    expect(run(savedState(), { type: 'removeItems', localIds: ['i2'] }).lastRemoved?.label).toBe('2.stl');
  });

  it('undo only un-queues the deletes of the rows it restores', () => {
    const s = run(savedState(), { type: 'removeItems', localIds: ['i1'] }, { type: 'dismissUndo' }, { type: 'removeItems', localIds: ['i2'] }, { type: 'undo' });
    expect(s.deleted.itemIds).toEqual([50]);
    expect(ids(s.draft.items)).toEqual(['i2', 'i3']);
  });

  it.each([
    ['link', 'l1', 'linkIds', 70, 'Spec'],
    ['part', 'p1', 'partIds', 80, 'magnet'],
  ] as const)('removing a saved %s queues its delete; undo restores it in place and un-queues it', (kind, localId, key, id, label) => {
    const s0 = savedState();
    const removed = run(s0, { type: 'remove', kind, localId });
    expect(removed.deleted[key]).toEqual([id]);
    expect(removed.lastRemoved).toMatchObject({ kind, label, index: 0 });
    const restored = run(removed, { type: 'undo' });
    expect(restored.draft).toEqual(s0.draft);
    expect(restored.deleted[key]).toEqual([]);
  });

  it('puts a removed middle link back at its index', () => {
    const s0 = run(savedState(), { type: 'addLink' }, { type: 'addLink' });
    const middle = s0.draft.links[1]!.localId;
    const s = run(s0, { type: 'remove', kind: 'link', localId: middle }, { type: 'undo' });
    expect(ids(s.draft.links)).toEqual(ids(s0.draft.links));
  });

  it('does not queue a delete for a row that was never saved', () => {
    const s0 = run(savedState(), { type: 'addLink' }, { type: 'addPart' }, { type: 'addFile', file: FILE, groupId: null, defaultGroupId: null });
    const s = run(s0,
      { type: 'remove', kind: 'link', localId: s0.draft.links[1]!.localId },
      { type: 'remove', kind: 'part', localId: s0.draft.parts[1]!.localId },
      { type: 'removeItems', localIds: [s0.draft.items[3]!.localId] });
    expect(s.deleted).toEqual({ itemIds: [], linkIds: [], partIds: [] });
  });

  it('labels a link by URL without a label, a blank link and an unnamed part generically', () => {
    const s0 = run(savedState(), { type: 'addLink' }, { type: 'addPart' });
    const newLink = s0.draft.links[1]!.localId;
    expect(run(s0, { type: 'remove', kind: 'link', localId: newLink }).lastRemoved?.label).toBe('link');
    const withUrl = run(s0, { type: 'updateLink', localId: newLink, patch: { url: 'https://y.test' } }, { type: 'remove', kind: 'link', localId: newLink });
    expect(withUrl.lastRemoved?.label).toBe('https://y.test');
    expect(run(s0, { type: 'remove', kind: 'part', localId: s0.draft.parts[1]!.localId }).lastRemoved?.label).toBe('part');
  });

  it('ignores unknown rows, and undo/dismiss with nothing removed', () => {
    const s0 = savedState();
    expect(run(s0, { type: 'removeItems', localIds: ['nope'] })).toBe(s0);
    expect(run(s0, { type: 'remove', kind: 'link', localId: 'nope' })).toBe(s0);
    expect(run(s0, { type: 'remove', kind: 'part', localId: 'nope' })).toBe(s0);
    expect(run(s0, { type: 'undo' })).toBe(s0);
    expect(run(s0, { type: 'dismissUndo' })).toBe(s0);
  });

  it('dismissing drops the undo but keeps the removal and its pending delete', () => {
    const s = run(savedState(), { type: 'remove', kind: 'link', localId: 'l1' }, { type: 'dismissUndo' });
    expect(s.lastRemoved).toBeNull();
    expect(s.draft.links).toEqual([]);
    expect(s.deleted.linkIds).toEqual([70]);
  });
});

describe('synced / saved', () => {
  it.each(['item', 'link', 'part'] as const)('stamps a created %s with its server id', kind => {
    const s0 = run(savedState(), { type: 'addLink' }, { type: 'addPart' }, { type: 'addFile', file: FILE, groupId: null, defaultGroupId: null });
    const rows = kind === 'item' ? s0.draft.items : kind === 'link' ? s0.draft.links : s0.draft.parts;
    const localId = rows[rows.length - 1]!.localId;
    const s = run(s0, { type: 'synced', event: { type: 'created', kind, localId, id: 99 } });
    const after = kind === 'item' ? s.draft.items : kind === 'link' ? s.draft.links : s.draft.parts;
    expect(after.map(r => r.serverId).slice(-1)).toEqual([99]);
    expect(after.slice(0, -1)).toEqual(rows.slice(0, -1));
  });

  it.each([
    ['item', { type: 'removeItems', localIds: ['i1', 'i3'] }, 50, 'itemIds', [52]],
    ['link', { type: 'remove', kind: 'link', localId: 'l1' }, 70, 'linkIds', []],
    ['part', { type: 'remove', kind: 'part', localId: 'p1' }, 80, 'partIds', []],
  ] as const)('un-queues a %s delete once it has gone through', (kind, remove, id, key, left) => {
    const s = run(savedState(), remove as BuilderAction, { type: 'synced', event: { type: 'deleted', kind, id } });
    expect(s.deleted[key]).toEqual(left);
  });

  it('makes undo re-create (not update) removed rows whose delete went through', () => {
    const items = run(savedState(), { type: 'removeItems', localIds: ['i1', 'i3'] },
      { type: 'synced', event: { type: 'deleted', kind: 'item', id: 50 } }, { type: 'undo' });
    expect(items.draft.items.map(i => i.serverId)).toEqual([undefined, 51, 52]);
    expect(items.deleted.itemIds).toEqual([]);                    // i3 is back too, so its delete is off

    const link = run(savedState(), { type: 'remove', kind: 'link', localId: 'l1' },
      { type: 'synced', event: { type: 'deleted', kind: 'link', id: 70 } }, { type: 'undo' });
    expect(link.draft.links[0]).toMatchObject({ localId: 'l1', url: 'https://x.test', serverId: undefined });

    const part = run(savedState(), { type: 'remove', kind: 'part', localId: 'p1' },
      { type: 'synced', event: { type: 'deleted', kind: 'part', id: 80 } }, { type: 'undo' });
    expect(part.draft.parts[0]).toMatchObject({ localId: 'p1', serverId: undefined });
  });

  it('leaves the undo alone when a different row is deleted', () => {
    const removed = run(savedState(), { type: 'removeItems', localIds: ['i1'] });
    for (const e of [{ kind: 'part', id: 50 }, { kind: 'item', id: 52 }] as const) {
      expect(run(removed, { type: 'synced', event: { type: 'deleted', ...e } }).lastRemoved).toBe(removed.lastRemoved);
    }
    const link = run(savedState(), { type: 'remove', kind: 'link', localId: 'l1' });
    expect(run(link, { type: 'synced', event: { type: 'deleted', kind: 'link', id: 71 } }).lastRemoved).toBe(link.lastRemoved);
    const part = run(savedState(), { type: 'remove', kind: 'part', localId: 'p1' });
    expect(run(part, { type: 'synced', event: { type: 'deleted', kind: 'part', id: 81 } }).lastRemoved).toBe(part.lastRemoved);
  });

  it('clears the id of a restored row whose delete lands after the undo (undo during the save)', () => {
    const s = run(savedState(), { type: 'remove', kind: 'link', localId: 'l1' }, { type: 'undo' },
      { type: 'synced', event: { type: 'deleted', kind: 'link', id: 70 } });
    expect(s.draft.links[0]).toMatchObject({ localId: 'l1', serverId: undefined });
    const items = run(savedState(), { type: 'removeItems', localIds: ['i2'] }, { type: 'undo' },
      { type: 'synced', event: { type: 'deleted', kind: 'item', id: 51 } });
    expect(items.draft.items.map(i => i.serverId)).toEqual([50, undefined, 52]);
    const parts = run(savedState(), { type: 'remove', kind: 'part', localId: 'p1' }, { type: 'undo' },
      { type: 'synced', event: { type: 'deleted', kind: 'part', id: 80 } });
    expect(parts.draft.parts[0]!.serverId).toBeUndefined();
  });

  it.each(['item', 'link', 'part'] as const)('queues the delete of a %s created after it was removed, and undo keeps it', kind => {
    const s0 = run(savedState(), { type: 'addLink' }, { type: 'addPart' }, { type: 'addFile', file: FILE, groupId: null, defaultGroupId: null });
    const rows = kind === 'item' ? s0.draft.items : kind === 'link' ? s0.draft.links : s0.draft.parts;
    const localId = rows[rows.length - 1]!.localId;
    const remove: BuilderAction = kind === 'item' ? { type: 'removeItems', localIds: [localId] } : { type: 'remove', kind, localId };
    const key = kind === 'item' ? 'itemIds' : kind === 'link' ? 'linkIds' : 'partIds';
    const s = run(s0, remove, { type: 'synced', event: { type: 'created', kind, localId, id: 99 } });
    expect(s.deleted[key]).toEqual([99]);                       // the server row the draft no longer has
    const back = run(s, { type: 'undo' });
    expect(back.deleted[key]).toEqual([]);
    const restored = kind === 'item' ? back.draft.items : kind === 'link' ? back.draft.links : back.draft.parts;
    expect(restored.find(r => r.localId === localId)?.serverId).toBe(99);   // updated next save, not created again
  });

  it('queues the delete of a created row that was removed and whose undo was dismissed', () => {
    const s0 = run(savedState(), { type: 'addLink' });
    const localId = s0.draft.links[1]!.localId;
    const s = run(s0, { type: 'remove', kind: 'link', localId }, { type: 'dismissUndo' },
      { type: 'synced', event: { type: 'created', kind: 'link', localId, id: 99 } });
    expect(s.deleted.linkIds).toEqual([99]);
  });

  it('counts removals: only a new removal moves the undo clock', () => {
    const s0 = savedState();
    const r1 = run(s0, { type: 'remove', kind: 'link', localId: 'l1' });
    expect(r1.removalSeq).toBe(s0.removalSeq + 1);
    const synced = run(r1, { type: 'synced', event: { type: 'deleted', kind: 'link', id: 70 } });
    expect(synced.removalSeq).toBe(r1.removalSeq);
    expect(run(synced, { type: 'removeItems', localIds: ['i1'] }).removalSeq).toBe(r1.removalSeq + 1);
    expect(run(s0, { type: 'removeItems', localIds: ['nope'] }).removalSeq).toBe(s0.removalSeq);
  });

  it('sets the clean baseline on save', () => {
    expect(run(savedState(), { type: 'saved', snap: 'S' }).cleanSnap).toBe('S');
  });
});
