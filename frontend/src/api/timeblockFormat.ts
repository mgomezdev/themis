// BIZ-402: display helpers for priority timeblocks (shared by Settings and the Queue banner).

export const DAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];

/** "4 h" / "90 min" for a threshold in minutes. */
export function formatThreshold(minutes: number): string {
  return minutes % 60 === 0 ? `${minutes / 60} h` : `${minutes} min`;
}

/** The start days as "Mon, Tue, …", or "Every day". */
export function formatDays(days: number[]): string {
  if (days.length === 7) return 'Every day';
  return days.map(d => DAYS[d]).join(', ');
}
