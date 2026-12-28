import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { Icons } from '../components/icons';
import { Empty } from '../components/ui';
import { StatusPill } from '../components/ui';
import { LateReportModal, OutcomeCell } from '../components/JobResults';
import { canReprint, ReprintJobButton } from '../components/ReprintJobButton';
import { plateLabel } from '../lib/plateLabel';
import { timeDelta } from '../lib/timeDelta';
import type { StatusKey } from '../data/types';
import { apiFetch } from '../api/client';
import type { Refine, Schemas } from '../api/schemaTypes';

// `project_item_quantities` (item id -> quantity) is free-form JSON in the OpenAPI schema.
type HistoryJob = Refine<Schemas['JobHistoryOut'], { project_item_quantities: Record<string, number> | null }>;

function fmtTime(minutes: number): string {
  const h = Math.floor(minutes / 60);
  const m = minutes % 60;
  return h > 0 ? `${h}h ${m}m` : `${m}m`;
}

/** The estimate the real time is held against: the sliced file that was sent, else the earlier test slice. */
function slicedSeconds(j: HistoryJob): number | null {
  return j.actual_seconds ?? j.estimate_seconds;
}

function fmtDate(iso: string | null): string {
  if (!iso) return '—';
  try {
    return new Date(iso).toLocaleString(undefined, {
      month: 'short', day: 'numeric', year: 'numeric',
      hour: '2-digit', minute: '2-digit',
    });
  } catch {
    return iso;
  }
}

export function HistoryScreen() {
  const [jobs, setJobs] = useState<HistoryJob[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [outcomingJob, setOutcomingJob] = useState<HistoryJob | null>(null);

  function fetchJobs(alive: { v: boolean }) {
    apiFetch('/api/v1/jobs/history')
      .then(r => r.ok ? (r.json() as Promise<HistoryJob[]>) : Promise.reject(new Error(`${r.status} ${r.statusText}`)))
      .then(data => { if (alive.v) { setJobs(data); setLoading(false); } })
      .catch(e => { if (alive.v) { setError(String(e)); setLoading(false); } });
  }

  useEffect(() => {
    const alive = { v: true };
    fetchJobs(alive);
    return () => { alive.v = false; };
  }, []);

  if (loading) return <div className="muted small" style={{ padding: 16 }}>Loading…</div>;
  if (error) return <div style={{ padding: 16, color: 'var(--err)', fontSize: 13 }}>{error}</div>;
  if (jobs.length === 0) {
    return <Empty icon={Icons.clock} title="No completed jobs yet." />;
  }

  return (
    <>
      {outcomingJob && (
        <LateReportModal
          jobId={outcomingJob.id}
          onClose={() => setOutcomingJob(null)}
          onSaved={() => {
            const alive = { v: true };
            fetchJobs(alive);
          }}
        />
      )}
      <div style={{ overflowX: 'auto' }}>
        <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 13 }}>
          <thead>
            <tr style={{ borderBottom: '1px solid var(--border-1)', textAlign: 'left', color: 'var(--text-3)' }}>
              <th style={{ padding: '8px 12px', fontWeight: 500 }}>Date</th>
              <th style={{ padding: '8px 12px', fontWeight: 500 }}>Job</th>
              <th style={{ padding: '8px 12px', fontWeight: 500 }}>Printer</th>
              <th style={{ padding: '8px 12px', fontWeight: 500 }}>Status</th>
              <th style={{ padding: '8px 12px', fontWeight: 500 }}>Project</th>
              <th style={{ padding: '8px 12px', fontWeight: 500 }}>Est. Filament</th>
              <th style={{ padding: '8px 12px', fontWeight: 500 }}>Est. Time</th>
              <th style={{ padding: '8px 12px', fontWeight: 500 }}>Act. Filament</th>
              <th style={{ padding: '8px 12px', fontWeight: 500 }}>Real Time</th>
              <th style={{ padding: '8px 12px', fontWeight: 500 }}>Outcome</th>
              <th aria-label="Actions" />
            </tr>
          </thead>
          <tbody>
            {jobs.map(j => (
              <tr key={j.id} style={{ borderBottom: '1px solid var(--border-1)' }}>
                <td style={{ padding: '8px 12px', color: 'var(--text-1)', whiteSpace: 'nowrap' }}>
                  {fmtDate(j.completed_at ?? j.updated_at)}
                </td>
                <td style={{ padding: '8px 12px', color: 'var(--text-1)' }}>
                  <Link to={`/jobs/${j.id}`} className="history-job">{plateLabel(j)}</Link>
                  <div className="tiny muted">{j.file_name ?? `File ${j.uploaded_file_id}`}</div>
                </td>
                <td style={{ padding: '8px 12px', color: 'var(--text-1)' }}>
                  {j.printer_name ?? '—'}
                </td>
                <td style={{ padding: '8px 12px' }}>
                  <StatusPill status={j.status as StatusKey} />
                </td>
                <td style={{ padding: '8px 12px' }}>
                  {j.project_id ? (
                    <Link to={`/projects/${j.project_id}`} style={{ color: 'var(--accent)', textDecoration: 'none' }}>
                      {j.project_name ?? `Project ${j.project_id}`}
                    </Link>
                  ) : '—'}
                </td>
                <td style={{ padding: '8px 12px', color: 'var(--text-1)', whiteSpace: 'nowrap' }}>
                  {j.estimate_filament_grams !== null ? `${j.estimate_filament_grams.toFixed(1)} g` : '—'}
                </td>
                <td style={{ padding: '8px 12px', color: 'var(--text-1)', whiteSpace: 'nowrap' }}>
                  {slicedSeconds(j) !== null ? fmtTime(Math.round(slicedSeconds(j)! / 60)) : '—'}
                </td>
                <td style={{ padding: '8px 12px', color: 'var(--text-1)', whiteSpace: 'nowrap' }}>
                  {j.actual_filament_grams !== null ? `${j.actual_filament_grams.toFixed(1)} g` : '—'}
                </td>
                <td style={{ padding: '8px 12px', color: 'var(--text-1)', whiteSpace: 'nowrap' }}>
                  {j.printed_seconds !== null ? fmtTime(Math.round(j.printed_seconds / 60)) : '—'}
                  {timeDelta(slicedSeconds(j), j.printed_seconds) && (
                    <div className="tiny muted">{timeDelta(slicedSeconds(j), j.printed_seconds)}</div>
                  )}
                </td>
                <td style={{ padding: '8px 12px' }}>
                  <OutcomeCell job={j} busy={outcomingJob !== null} onReport={() => setOutcomingJob(j)} />
                </td>
                <td className="history-actions">
                  {canReprint(j) && <ReprintJobButton jobId={j.id} />}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}
