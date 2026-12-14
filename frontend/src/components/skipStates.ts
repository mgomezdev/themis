import type { PlateState } from './plateMap/layout';

/** Skip states on the plate map (BIZ-396). Hex: the plate map only takes #rgb / #rrggbb. */
export const SKIP_STATES: PlateState[] = [
  { id: 'printing', name: 'Printing', color: '#4dabf7' },
  { id: 'selected', name: 'To skip', color: '#e03131' },
  { id: 'skipped', name: 'Skipped', color: '#868e96' },
  { id: 'done', name: 'Done', color: '#2f9e44' },
  { id: 'unknown', name: 'Not reported', color: '#ced4da' },
];

