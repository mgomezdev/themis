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

/** "2 h 15 min left" / "40 min left" until `endsAt`; "ending" once it has passed. */
export function formatTimeLeft(endsAt: string, now: number = Date.now()): string {
  const minutes = Math.ceil((Date.parse(endsAt) - now) / 60_000);
  if (minutes <= 0) return 'ending';
  const h = Math.floor(minutes / 60), m = minutes % 60;
  return `${h ? `${h} h` : ''}${h && m ? ' ' : ''}${m ? `${m} min` : ''} left`;
}
