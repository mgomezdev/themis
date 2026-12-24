// The part library as screens show it, and how a chosen part becomes rows of a project. Rules live on the server
// (services/part_library.py); here is only wording and which file goes with which line.
import type { Part, PartFile, PartKind, PartLine } from '../api/parts';
import type { FileId, PartId } from '../api/ids';

export const KIND_LABEL: Record<PartKind, string> = { printed: 'Printed', purchased: 'Purchased', assembly: 'Assembly' };

export const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

/** One line under a part's name: what makes it, or what it holds. */
export function partSummary(p: Pick<Part, 'kind' | 'files' | 'components' | 'supplier' | 'part_number'>): string {
  if (p.kind === 'purchased') return [p.supplier, p.part_number].filter(Boolean).join(' · ') || 'Bought in';
  if (p.kind === 'assembly') return p.components.length ? plural(p.components.length, 'part') : 'No parts yet';
  if (p.files.length === 0) return 'No file yet';
  const byDefault = p.files.find(f => f.is_default);
  if (p.files.length === 1) return p.files[0]!.filename;
  return `${p.files.length} files, ${byDefault ? `uses ${byDefault.filename}` : 'no default'}`;
}

/** A linked file, with what of it is the part: "kit.3mf · lid_a, lid_b". */
export function fileLabel(f: Pick<PartFile, 'filename' | 'targets'>): string {
  const inside = f.targets.map(t => t.target_label).filter(Boolean);
  return inside.length ? `${f.filename} · ${inside.join(', ')}` : f.filename;
}

export const matchesPart = (p: Pick<Part, 'name' | 'part_number' | 'supplier'>, search: string) => {
  const q = search.trim().toLowerCase();
  return !q || [p.name, p.part_number, p.supplier].some(v => v?.toLowerCase().includes(q));
};

// ---- bringing a part into a project ----

/** A line of a part's contents with the file it will use; no file = it goes in as a line that says so (or is bought). */
export interface PartPick { line: PartLine; fileId: FileId | null }

const choices = (line: PartLine) => line.files.filter(f => f.usable);

/** There is something to print it from and nothing says which: several files, or the default is missing. */
export const mustChoose = (line: PartLine) => line.file_id === null && choices(line).length > 0;
/** There is more than one file it could use, or one that needs a yes. */
export const canChoose = (line: PartLine) => mustChoose(line) || choices(line).length > 1;

/** The picks for `lines`: the person's choice where they made one, else the server's (the default, or the only file). */
export const picksFor = (lines: readonly PartLine[], chosen: ReadonlyMap<PartId, FileId>): PartPick[] =>
  lines.map(line => ({ line, fileId: chosen.get(line.part_id) ?? line.file_id }));

/** What was added, for the person who can't see every new row from where they are. */
export function addedMessage(name: string, picks: readonly PartPick[], times = 1): string {
  if (picks.length === 0) return `${name} has no parts yet, so nothing was added. Add them in the part library.`;
  const pieces = (of: readonly PartPick[]) => times * of.reduce((n, p) => n + p.line.quantity, 0);
  const print = pieces(picks.filter(p => p.fileId !== null));
  const buy = pieces(picks.filter(p => p.line.kind === 'purchased'));
  const waiting = picks.filter(p => p.fileId === null && p.line.kind !== 'purchased').map(p => p.line.name);
  const counts = [print ? `${print} to print` : '', buy ? `${buy} to buy` : ''].filter(Boolean).join(', ');
  return `Added ${name}${counts ? `: ${counts}` : ''}.${waiting.length
    ? ` No file yet for ${waiting.join(', ')}: listed under Non-printed parts in Details until there is one.` : ''}`;
}
