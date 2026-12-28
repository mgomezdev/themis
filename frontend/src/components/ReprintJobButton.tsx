// Queue a finished job (one that is in no project) again, behind a confirm step, and open the new job.
import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { Icons } from './icons';
import { reprintJob } from '../api/queue';
import type { JobId } from '../api/ids';

/** Whether a job offers Reprint: it is over and no project owns it (a project is reprinted as a whole). */
export const canReprint = (job: { status: string; project_id: number | null }) =>
  job.project_id === null && ['complete', 'cancelled', 'failed'].includes(job.status);

export function ReprintJobButton({ jobId, className = 'btn sm' }: { jobId: JobId; className?: string }) {
  const navigate = useNavigate();
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function reprint() {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      navigate(`/jobs/${(await reprintJob(jobId)).id}`);
      setConfirming(false);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="col gap-2">
      {confirming ? (
        <div className="row gap-2">
          <button className="btn primary sm grow" autoFocus disabled={busy} onClick={() => void reprint()}>Add to queue</button>
          <button className="btn sm" disabled={busy} onClick={() => { setConfirming(false); setError(null); }}>Cancel</button>
        </div>
      ) : (
        <button className={className} onClick={() => setConfirming(true)}>{Icons.refresh} Reprint</button>
      )}
      {error && <div role="alert" className="small text-err">{error}</div>}
    </div>
  );
}
