// BIZ-402: tells the queue view when a priority timeblock is reordering claims (long jobs first).
import { useEffect, useState } from 'react';
import { getActiveTimeblock, type Timeblock } from '../../api/timeblocks';
import { formatThreshold } from '../../api/timeblockFormat';

const POLL_MS = 60_000;

export function ActiveTimeblockBanner() {
  const [block, setBlock] = useState<Timeblock | null>(null);
  useEffect(() => {
    let alive = true;
    const poll = () => { getActiveTimeblock().then(b => { if (alive) setBlock(b); }).catch(() => { if (alive) setBlock(null); }); };
    poll();
    const id = setInterval(poll, POLL_MS);
    return () => { alive = false; clearInterval(id); };
  }, []);
  if (!block) return null;
  return (
    <div role="status" aria-label="Priority timeblock" className="tint" style={{ padding: '10px 14px', marginBottom: 14, borderRadius: 6 }}>
      <span className="small">
        <strong>{block.name}</strong> is active until {block.end_time}: jobs estimated at {formatThreshold(block.long_job_minutes)} or
        more start first; shorter jobs wait unless no long job fits a printer.
      </span>
    </div>
  );
}
