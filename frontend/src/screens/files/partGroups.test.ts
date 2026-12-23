import { describe, expect, it } from 'vitest';
import { groupsProblem, WHOLE_FILE, type PartTarget } from './partGroups';

const plate: PartTarget = { kind: '3mf_plate', ref: '1', label: 'Plate 1' };
const lid: PartTarget = { kind: '3mf_object', ref: '8', label: 'lid' };

describe('groupsProblem', () => {
  it('refuses one part that is both a plate and an object', () => {
    expect(groupsProblem([{ name: 'Box', targets: [plate, lid] }])).toMatch(/^“Box” mixes plates and objects/);
  });
  it('lets different parts be a plate and an object, and an unnamed whole file be', () => {
    expect(groupsProblem([{ name: 'Box', targets: [plate] }, { name: 'Lid', targets: [lid] }])).toBeNull();
    expect(groupsProblem([{ name: '', targets: [WHOLE_FILE] }])).toBeNull();
  });
});
