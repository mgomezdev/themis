// Job detail sidebar: everything an operator can do to the job, in one card (edit, unblock, mark done, remove).
import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { Icons } from '../../components/icons';
import { cancelJob, completeJobManually, getJobDetails, releaseWarningHold, unblockJob, type ApiJobDetails } from '../../api/queue';
import { asPrinterId, type PrinterId } from '../../api/ids';
import { canReprint, ReprintJobButton } from '../../components/ReprintJobButton';

const message = (e: unknown) => (e instanceof Error ? e.message : String(e));

/** "Mark as already completed": a confirm step (and a printer pick when several are eligible) before it commits. */
function CompleteManually({ job, onJobChanged }: { job: ApiJobDetails; onJobChanged: (job: ApiJobDetails) => void }) {
  const [open, setOpen] = useState(false);
  const [printerId, setPrinterId] = useState<PrinterId | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  function start() {
    setError(null);
    setPrinterId(job.assigned_printer?.id ?? (job.printer_configs.length === 1 ? job.printer_configs[0]!.printer_id : null));
    setOpen(true);
  }

  async function confirm() {
    if (printerId == null || busy) return;
    setBusy(true);
    setError(null);
    try {
      await completeJobManually(job.id, printerId);
      onJobChanged(await getJobDetails(job.id));
      setOpen(false);
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }

  if (!open) {
    return <button className="btn sm w-full" onClick={start}>{Icons.check} Mark as already completed</button>;
  }
  return (
    <div className="col gap-2 jd-confirm">
      <div className="text-warn fs-base">This will mark the job complete without actually printing it — this can't be undone.</div>
      {job.printer_configs.length > 1 && (
        <select className="input" value={printerId ?? ''} onChange={e => setPrinterId(asPrinterId(Number(e.target.value)))}>
          <option value="" disabled>Choose a printer…</option>
          {job.printer_configs.map(cfg => <option key={cfg.printer_id} value={cfg.printer_id}>{cfg.printer_name}</option>)}
        </select>
      )}
      {error && <div className="small text-err">{error}</div>}
      <div className="row gap-2">
        <button className="btn primary sm grow" disabled={busy || printerId == null} onClick={() => void confirm()}>
          {busy ? 'Slicing…' : 'Confirm'}
        </button>
        <button className="btn sm grow" disabled={busy} onClick={() => setOpen(false)}>Cancel</button>
      </div>
    </div>
  );
}

export function JobActions({ job, onJobChanged, onError }: {
  job: ApiJobDetails; onJobChanged: (job: ApiJobDetails) => void; onError: (message: string) => void;
}) {
  const navigate = useNavigate();
  const [unblocking, setUnblocking] = useState(false);
  const [releasing, setReleasing] = useState(false);
  const [cancelling, setCancelling] = useState(false);

  const isBlocked = job.status === 'blocked';
  const editable = isBlocked || job.status === 'failed' || job.status === 'queued';
  const canComplete = !['complete', 'cancelled', 'failed'].includes(job.status);
  const cancellable = ['queued', 'slicing', 'uploading', 'printing', 'paused', 'failed', 'blocked', 'sliced'].includes(job.status);
  if (!editable && !isBlocked && !canComplete && !cancellable && !canReprint(job)) return null;

  async function unblock() {
    if (unblocking) return;
    setUnblocking(true);
    try { await unblockJob(job.id); navigate('/queue'); }
    catch (e) { onError(`Unblock failed: ${message(e)}`); }
    finally { setUnblocking(false); }
  }

  async function release() {
    if (releasing) return;
    setReleasing(true);
    try { onJobChanged({ ...job, ...await releaseWarningHold(job.id) }); }
    catch (e) { onError(`Release failed: ${message(e)}`); }
    finally { setReleasing(false); }
  }

  async function cancel() {
    if (cancelling) return;
    setCancelling(true);
    try { await cancelJob(job.id); navigate(-1); }
    catch (e) { onError(`Cancel failed: ${message(e)}`); }
    finally { setCancelling(false); }
  }

  return (
    <div className="card jd-side-card col gap-2" data-testid="job-actions">
      <div className="tag-key">Actions</div>
      {job.warning_held && (
        <button className="btn primary sm w-full" disabled={releasing} onClick={() => void release()}>
          {Icons.check} Print anyway
        </button>
      )}
      {isBlocked && (
        <button className="btn primary sm w-full" disabled={unblocking} onClick={() => void unblock()}>
          {Icons.refresh} Unblock — retry at top of queue
        </button>
      )}
      {editable && (
        <button className="btn sm w-full" onClick={() => navigate(`/jobs/${job.id}/edit`)}>
          {Icons.wrench} Edit slicer settings
        </button>
      )}
      {canReprint(job) && <ReprintJobButton jobId={job.id} className="btn sm w-full" />}
      {canComplete && <CompleteManually job={job} onJobChanged={onJobChanged} />}
      {cancellable && (
        <button className="btn ghost sm w-full text-err" disabled={cancelling} onClick={() => void cancel()}>
          {Icons.trash} {job.status === 'failed' ? 'Remove failed job' : 'Remove from queue'}
        </button>
      )}
    </div>
  );
}
