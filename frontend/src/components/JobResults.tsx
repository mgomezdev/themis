// Reporting what came off a finished project plate, away from the printer's plate-clear: History rows and the Queue's finished jobs.
import { useEffect, useState } from 'react';
import { PrintResultsModal } from './PrintResultsModal';
import { reportable, type ResultsJob } from '../lib/jobResults';
import { getJobPlateResults, reportJobResults } from '../api/queue';
import type { PlateResults } from '../api/printers';
import type { JobId } from '../api/ids';

/** Report or correct what came off a finished project plate (loads its parts and plate map, then the shared closeout dialog).
 *  Saving records the results only: the printer keeps its "Ready for new work" gate. */
export function LateReportModal({ jobId, onClose, onSaved }: { jobId: JobId; onClose: () => void; onSaved: () => void }) {
  const [pending, setPending] = useState<PlateResults | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  useEffect(() => {
    getJobPlateResults(jobId).then(setPending).catch(e => setLoadError(e instanceof Error ? e.message : String(e)));
  }, [jobId]);
  if (loadError) return (
    <div role="alert" className="notice err small" style={{ margin: 12 }}>
      {loadError} <button className="btn ghost sm" onClick={onClose}>Close</button>
    </div>
  );
  if (!pending) return null;
  return <PrintResultsModal pending={pending} onClose={onClose} onDone={() => { onSaved(); onClose(); }}
                            onSubmit={async closeout => { await reportJobResults(jobId, closeout); }} />;
}

export function OutcomeCell({ job: j, busy, onReport }: { job: ResultsJob; busy: boolean; onReport: () => void }) {
  if (j.outcome === 'reviewed') return <span style={{ color: 'var(--ok)', fontSize: 12, fontWeight: 500 }}>&#x2713; Reviewed</span>;
  if (j.outcome === 'assumed_failed') {
    return <span className="muted small" title="Cleared without results; its parts are being printed again">Assumed failed</span>;
  }
  if (!reportable(j)) return <>—</>;
  if (j.outcome === 'assumed_good') {
    return (
      <span className="row gap-2" style={{ alignItems: 'center' }}>
        <span className="muted small" title="Cleared without results">Assumed OK</span>
        <button className="btn sm" disabled={busy} onClick={onReport}>Change</button>
      </span>
    );
  }
  return <button className="btn sm" disabled={busy} onClick={onReport}>Report results</button>;
}
