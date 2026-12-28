import { fmtTime } from '../data/helpers';

/** How the real print time differs from the slicer's estimate, e.g. "+55m (+10%)"; null without both. */
export function timeDelta(estimate: number | null, real: number | null): string | null {
  if (!estimate || real === null) return null;
  const diff = real - estimate;
  const minutes = Math.round(Math.abs(diff) / 60);
  if (minutes === 0) return 'on estimate';
  const sign = diff > 0 ? '+' : '−';
  return `${sign}${fmtTime(minutes)} (${sign}${Math.round((Math.abs(diff) / estimate) * 100)}%)`;
}
