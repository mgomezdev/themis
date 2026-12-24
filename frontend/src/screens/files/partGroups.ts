// Files: a file's part names as the editor shows them. The API stores one name per target (the whole file, a plate, an object);
// a person thinks in parts, each made of one or more targets (a model split into STLs and merged into one 3MF is one part).
import type { FilePart, FilePartInput } from '../../api/files';

export type PartTarget = { kind: FilePart['target_kind']; ref: string | null; label: string };
export type PartGroup = { name: string; targets: PartTarget[] };

export const WHOLE_FILE: PartTarget = { kind: 'file', ref: null, label: 'Whole file' };
export const targetKey = (t: PartTarget) => `${t.kind}:${t.ref ?? ''}`;

/** One group per name, in the file's order. A file nobody named yet starts as one unnamed part: the whole file. */
export function groupParts(parts: readonly FilePart[]): PartGroup[] {
  const groups = new Map<string, PartGroup>();
  for (const p of parts) {
    const target: PartTarget = p.target_kind === 'file' ? WHOLE_FILE
      : { kind: p.target_kind, ref: p.target_ref, label: p.target_label ?? p.target_ref ?? '' };
    const group = groups.get(p.name) ?? { name: p.name, targets: [] };
    group.targets.push(target);
    groups.set(p.name, group);
  }
  return groups.size ? [...groups.values()] : [{ name: '', targets: [WHOLE_FILE] }];
}

/** What to save: the named parts. */
export const partsToSave = (groups: readonly PartGroup[]): FilePartInput[] =>
  groups.filter(g => g.name.trim()).flatMap(g => g.targets.map(t => ({ name: g.name.trim(), target_kind: t.kind, target_ref: t.ref })));

/** Why the groups can't be saved as they are, or null. The whole file without a name is fine: nobody named it (any more). */
export function groupsProblem(groups: readonly PartGroup[]): string | null {
  for (const g of groups) {
    const name = g.name.trim();
    if (name && g.targets.length === 0) return `Choose which plate or object “${name}” is`;
    if (new Set(g.targets.map(t => t.kind)).size > 1) return `“${name || 'The part'}” mixes plates and objects: choose one or the other, or it could print twice`;
    const inside = g.targets.filter(t => t.kind !== 'file');
    if (!name && inside.length > 0) return `Name the part made of ${inside.map(t => t.label).join(', ')}, or remove it`;
  }
  return null;
}

/** The targets no group uses yet. */
export function freeTargets(all: readonly PartTarget[], groups: readonly PartGroup[]): PartTarget[] {
  const used = new Set(groups.flatMap(g => g.targets.map(targetKey)));
  return all.filter(t => !used.has(targetKey(t)));
}

const nameKey = (name: string) => name.trim().split(/\s+/).join(' ').toLowerCase();

export interface Renamed { from: string; to: string; /** Only its spelling differs: no question to ask. */ respelled: boolean }

/** Names in `next` that no part has, put on what used to be another part: the person either renamed that part or meant a new one. */
export function renamedParts(before: readonly PartGroup[], next: readonly PartGroup[], known: readonly string[]): Renamed[] {
  const taken = new Set([...known, ...before.map(g => g.name)].map(nameKey));
  const kept = new Set(next.map(g => nameKey(g.name)));
  const out: Renamed[] = [];
  for (const old of before) {
    const from = old.name.trim();
    const mine = new Set(old.targets.map(targetKey));
    const now = from && next.find(g => g.name.trim() && g.targets.some(t => mine.has(targetKey(t)))
      && (nameKey(g.name) === nameKey(from) ? g.name.trim() !== from : !kept.has(nameKey(from)) && !taken.has(nameKey(g.name))));
    if (now && !out.some(o => nameKey(o.to) === nameKey(now.name))) {
      out.push({ from, to: now.name.trim(), respelled: nameKey(now.name) === nameKey(from) });
    }
  }
  return out;
}
