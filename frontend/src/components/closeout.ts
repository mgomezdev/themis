import type { PlateResults } from '../api/printers';
import type { ProjectItemId } from '../api/ids';
import type { PlateState } from './plateMap/layout';

/** Plate closeout states (BIZ-404). Hex on purpose: the plate map only takes #rgb / #rrggbb, and the saved snapshot
 *  (backend `services/plate_closeout.py` STATES) uses the same ids and colours, so screen and image match. */
export const CLOSEOUT_STATES: PlateState[] = [
  { id: 'ok', name: 'Succeeded', color: '#2f9e44' },
  { id: 'failed', name: 'Failed', color: '#e03131' },
  { id: 'not_printed', name: 'Did not print', color: '#f2c200' },
];

export type Mark = 'failed' | 'not_printed';

export interface Marked { state: Mark; part: ProjectItemId | null }

/** Why the closeout can't be submitted yet (a red/yellow object with no part, or more of a part than the plate held). */
export function closeoutProblem(pending: PlateResults, marks: Record<string, Marked>): string | null {
  if (!pending.project_job) return null;
  const used = new Map<ProjectItemId, number>();
  for (const [label, m] of Object.entries(marks)) {
    if (m.part == null) return `Pick which part ${label} was`;
    used.set(m.part, (used.get(m.part) ?? 0) + 1);
  }
  for (const p of pending.parts) {
    if ((used.get(p.project_item_id) ?? 0) > p.quantity) return `More of ${p.file_name} marked than the plate held (${p.quantity})`;
  }
  return null;
}
