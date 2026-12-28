// BIZ-411: why a job is (or isn't) being picked, per printer; and why a printer is (or isn't) taking work, per job. The
// backend answers from the same rules the queue dispatches by, so this can't disagree with what the queue does.
import { useCallback, useEffect, useState } from 'react';
import { getJobDispatch, getPrinterDispatch, type JobDispatch, type PrinterDispatch } from '../api/dispatch';
import type { JobId, PrinterId } from '../api/ids';
import { PrinterThumb } from './ui';

function Verdict({ eligible, reason }: { eligible: boolean; reason: string | null | undefined }) {
  return eligible
    ? <span className="tiny" style={{ color: 'var(--ok)' }}>✓ eligible</span>
    : <span className="tiny muted">{reason ?? 'not eligible'}</span>;
}

function useLoad<T>(load: () => Promise<T>) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const refresh = useCallback(() => {
    setError(null);
    load().then(setData).catch((e: unknown) => setError(e instanceof Error ? e.message : String(e)));
  }, [load]);
  useEffect(() => { refresh(); }, [refresh]);
  return { data, error, refresh };
}

export function JobDispatchExplainer({ jobId }: { jobId: JobId }) {
  const load = useCallback(() => getJobDispatch(jobId), [jobId]);
  const { data, error, refresh } = useLoad<JobDispatch>(load);
  if (error) return <div className="tiny" style={{ color: 'var(--err)' }}>Couldn&apos;t explain dispatch: {error}</div>;
  if (data === null) return <div className="tiny muted">Checking printers…</div>;
  return (
    <div className="col gap-1" data-testid="job-dispatch">
      {data.job_reason && <div className="tiny" style={{ color: 'var(--warn)' }}>{data.job_reason}</div>}
      {data.printers.map(p => (
        <div key={p.printer_id} className="row between gap-2" style={{ alignItems: 'center' }}>
          <span className="small row gap-2"><PrinterThumb printerId={p.printer_id} size={24} />{p.printer_name}</span>
          <Verdict eligible={p.eligible} reason={p.reason} />
        </div>
      ))}
      {data.printers.length === 0 && <div className="tiny muted">No printers.</div>}
      <button className="btn ghost sm" style={{ alignSelf: 'flex-start' }} onClick={refresh}>Check again</button>
    </div>
  );
}

export function PrinterDispatchExplainer({ printerId }: { printerId: PrinterId }) {
  const load = useCallback(() => getPrinterDispatch(printerId), [printerId]);
  const { data, error, refresh } = useLoad<PrinterDispatch>(load);
  if (error) return <div className="tiny" style={{ color: 'var(--err)' }}>Couldn&apos;t explain dispatch: {error}</div>;
  if (data === null) return <div className="tiny muted">Checking the queue…</div>;
  const next = data.jobs.find(j => j.job_id === data.next_job_id);
  return (
    <div className="col gap-1" data-testid="printer-dispatch">
      <div className="small">
        {data.eligible
          ? (next ? <>Takes work. Next: <b>{next.name}</b></> : 'Takes work, but no queued job suits it')
          : <>Takes no queue work: <b>{data.reason}</b></>}
      </div>
      {data.jobs.map(j => (
        <div key={j.job_id} className="row between gap-2" style={{ alignItems: 'baseline' }}>
          <span className="small">#{j.job_id} {j.name}</span>
          <Verdict eligible={j.eligible} reason={j.reason} />
        </div>
      ))}
      <button className="btn ghost sm" style={{ alignSelf: 'flex-start' }} onClick={refresh}>Check again</button>
    </div>
  );
}
