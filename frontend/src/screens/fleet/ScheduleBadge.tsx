// Fleet (BIZ-403): a printer's availability schedule — on schedule / paused (with Resume) — and a warning when the current
// print will run past the schedule's end (the print finishes; only new queue pulls stop).
import { useState } from 'react';
import { resumeSchedule, type Schedule } from '../../api/schedules';
import { fmtTime } from '../../data/helpers';
import type { Printer } from '../../data/types';

/** The event time in this browser's timezone (the schedule window itself is in the Themis timezone). */
function clock(iso: string): string {
  return new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
}

export function ScheduleBadge({ printer: p, schedule, onChanged, now = Date.now() }: {
  printer: Printer; schedule: Schedule | undefined; onChanged: () => void; now?: number;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [choosing, setChoosing] = useState(false);
  if (p.scheduleId == null) return <span className="pill" style={{ color: 'var(--text-3)' }}>No schedule</span>;
  if (!schedule) return null;

  const next = schedule.next_event;
  const minutesToNext = (new Date(next.at).getTime() - now) / 60000;     // timeRemaining is in minutes
  const printing = p.status === 'printing' || p.status === 'paused';
  const runsPastEnd = !p.schedulePaused && printing && next.kind === 'end' && p.timeRemaining > minutesToNext;

  async function resume(applyNow: boolean) {
    setBusy(true); setError(null);
    try { await resumeSchedule(Number(p.id), applyNow); setChoosing(false); onChanged(); }
    catch (e) { setError(e instanceof Error ? e.message : 'Resume failed'); }
    finally { setBusy(false); }
  }

  if (p.schedulePaused) {
    return (
      <span className="row gap-1" style={{ alignItems: 'center' }}>
        <span className="pill warn" title={`Queue switched off by hand: "${schedule.name}" no longer switches it on or off`}>
          Schedule paused
        </span>
        {!choosing ? (
          <button className="btn ghost sm" onClick={() => setChoosing(true)}>Resume schedule</button>
        ) : (
          <>
            <button className="btn ghost sm" disabled={busy} onClick={() => void resume(true)}
                    title={`Set the queue to what "${schedule.name}" says right now`}>Apply window now</button>
            <button className="btn ghost sm" disabled={busy} onClick={() => void resume(false)}
                    title="Leave the queue as it is; the next start or end acts">From next event</button>
          </>
        )}
        {error && <span className="tiny" role="alert" style={{ color: 'var(--err)' }}>{error}</span>}
      </span>
    );
  }
  return (
    <span className="row gap-1" style={{ alignItems: 'center' }}>
      <span className="pill" title={`${schedule.start_time}–${schedule.end_time}; queue ${next.kind === 'start' ? 'on' : 'off'} at ${clock(next.at)} (your time)`}>
        On schedule: {schedule.name}
      </span>
      {runsPastEnd && (
        <span className="pill warn" title={`The schedule ends at ${clock(next.at)}; ${fmtTime(p.timeRemaining)} of printing left. The print finishes; no new job starts.`}>
          Runs past schedule end
        </span>
      )}
    </span>
  );
}
