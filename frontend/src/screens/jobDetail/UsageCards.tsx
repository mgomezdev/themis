// Job detail: what the slicer estimated and what the print actually used.
import { fmtTime } from '../../data/helpers';
import { timeDelta } from '../../lib/timeDelta';
import type { ApiJobDetails } from '../../api/queue';

type Breakdown = NonNullable<ApiJobDetails['estimate_filament_breakdown']>;

function FilamentBreakdown({ rows }: { rows: Breakdown | null | undefined }) {
  if (!rows || rows.length === 0) return null;
  return (
    <ul className="jd-breakdown">
      {rows.map(b => (
        <li key={b.extruder_index} className="small">
          T{b.extruder_index}: {b.filament_profile ?? '—'} — {b.grams.toFixed(1)} g
        </li>
      ))}
    </ul>
  );
}

function Row({ label, value }: { label: string; value: React.ReactNode }) {
  return (
    <div className="row between">
      <span className="small muted">{label}</span>
      <span className="num small">{value}</span>
    </div>
  );
}

export function EstimateCard({ job }: { job: ApiJobDetails }) {
  if (job.estimate_status === null) return null;
  return (
    <div className="card jd-card">
      <div className="jd-card-title">Estimate</div>
      {job.estimate_status === 'pending' && <p className="muted jd-flush">Estimating…</p>}
      {job.estimate_status === 'done' && job.estimate_seconds !== null && (
        <>
          <div className="col gap-2">
            <Row label="Time" value={fmtTime(Math.round(job.estimate_seconds / 60))} />
            <Row label="Filament" value={`${job.estimate_filament_grams?.toFixed(1)} g`} />
          </div>
          <FilamentBreakdown rows={job.estimate_filament_breakdown} />
          {job.estimate_preset_label && (
            <div className="small muted jd-note">
              {job.estimate_preset_label.printer_name} · {job.estimate_preset_label.process_profile}
            </div>
          )}
        </>
      )}
      {job.estimate_status === 'failed' && <p className="muted jd-flush">Estimate unavailable</p>}
    </div>
  );
}

export function ActualCard({ job }: { job: ApiJobDetails }) {
  if (!((job.status === 'complete' || job.status === 'failed') && (job.actual_filament_grams !== null || job.printed_seconds !== null))) return null;
  const sliced = job.actual_seconds ?? job.estimate_seconds;
  const delta = timeDelta(sliced, job.printed_seconds);
  return (
    <div className="card jd-card">
      <div className="jd-card-title">Actual</div>
      <div className="col gap-2">
        <Row label="Estimated time" value={sliced !== null ? fmtTime(Math.round(sliced / 60)) : '—'} />
        <Row label="Real time" value={job.printed_seconds !== null ? fmtTime(Math.round(job.printed_seconds / 60)) : '—'} />
        {delta && <Row label="Difference" value={delta} />}
        <Row label="Filament" value={job.actual_filament_grams !== null ? `${job.actual_filament_grams.toFixed(1)} g` : '—'} />
      </div>
      <FilamentBreakdown rows={job.actual_filament_breakdown} />
      {job.deduction_skipped && (
        <div className="text-warn fw-500 fs-base jd-note">
          {job.deduction_note
            ? `Filament usage was not recorded: ${job.deduction_note}.`
            : 'Print was aborted — please manually update your filament inventory.'}
        </div>
      )}
    </div>
  );
}
