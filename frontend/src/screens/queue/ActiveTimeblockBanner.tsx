// BIZ-402: tells the queue view when a priority timeblock is reordering claims (long jobs first): its window, the time left and
// how many waiting jobs it puts first or behind.
import { useEffect, useState } from 'react';
import { getActiveTimeblock, type TimeblockStatus } from '../../api/timeblocks';
import { formatThreshold, formatTimeLeft } from '../../api/timeblockFormat';

const POLL_MS = 60_000;

const jobs = (n: number) => `${n} ${n === 1 ? 'job' : 'jobs'}`;

export function ActiveTimeblockBanner() {
  const [status, setStatus] = useState<TimeblockStatus | null>(null);
  useEffect(() => {
    let alive = true;
    const poll = () => { getActiveTimeblock().then(s => { if (alive) setStatus(s); }).catch(() => { if (alive) setStatus(null); }); };
    poll();
    const id = setInterval(poll, POLL_MS);
    return () => { alive = false; clearInterval(id); };
  }, []);
  const block = status?.active;
  if (!status || !block) return null;
  const threshold = formatThreshold(block.long_job_minutes);
  return (
    <div role="status" aria-label="Priority timeblock" className="tint" style={{ padding: '10px 14px', marginBottom: 14, borderRadius: 6 }}>
      <div className="small">
        <strong>{block.name}</strong> {block.start_time}–{block.end_time}
        {status.ends_at && <> · {formatTimeLeft(status.ends_at)}</>}
      </div>
      <div className="small muted" style={{ marginTop: 2 }}>
        {status.long_waiting > 0
          ? `${jobs(status.long_waiting)} of ${threshold} or more start first`
          : `No waiting job is ${threshold} or more, so the queue runs in order`}
        {status.short_waiting > 0 && status.long_waiting > 0
          ? `; ${status.short_waiting} shorter ${status.short_waiting === 1 ? 'waits' : 'wait'} unless no long job fits a printer.`
          : '.'}
      </div>
    </div>
  );
}
