// BIZ-397: placing forecast intervals on the timeline (fractions of the visible window).
export const HOUR_PX = 48;

/** [left, width] in px of the interval [start, end) inside the window starting at `origin`, clipped to `hours`; null when outside. */
export function span(origin: number, hours: number, start: string, end: string): [number, number] | null {
  const max = hours * 3600_000;
  const a = Math.max(0, Date.parse(start) - origin);
  const b = Math.min(max, Date.parse(end) - origin);
  if (!(b > a)) return null;
  return [(a / 3600_000) * HOUR_PX, Math.max(2, ((b - a) / 3600_000) * HOUR_PX)];
}

/** Hour ticks from the first whole hour after `origin`: [offset px, label]. */
export function ticks(origin: number, hours: number): [number, string][] {
  const out: [number, string][] = [];
  const first = Math.ceil(origin / 3600_000) * 3600_000;
  for (let t = first; t < origin + hours * 3600_000; t += 3600_000) {
    const d = new Date(t);
    const label = d.getHours() === 0
      ? d.toLocaleDateString([], { weekday: 'short', day: 'numeric' })
      : d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
    out.push([((t - origin) / 3600_000) * HOUR_PX, label]);
  }
  return out;
}

/** Vertical time marks every half hour after `origin`: [offset px, true on a whole hour (where `ticks` puts its label)]. */
export function gridLines(origin: number, hours: number): [number, boolean][] {
  const out: [number, boolean][] = [];
  const first = Math.ceil(origin / 1800_000) * 1800_000;
  for (let t = first; t < origin + hours * 3600_000; t += 1800_000) {
    out.push([((t - origin) / 3600_000) * HOUR_PX, t % 3600_000 === 0]);
  }
  return out;
}
