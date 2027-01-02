import { useState, useEffect } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { fmtTime } from '../data/helpers';
import { StatusPill, Kv, PrinterThumb } from '../components/ui';
import { Icons } from '../components/icons';
import { SaveSliceControl, SliceCacheDebug, SliceCacheMarkers } from '../components/SliceCache';
import { isPresliced } from '../lib/fileKind';
import { getJobDetails, plateThumbnailUrl, closeoutSnapshotUrl, type ApiJobDetails } from '../api/queue';
import type { StatusKey } from '../data/types';
import { JobProjectControl } from '../components/JobProjectControl';
import { PrintRecordCard } from '../components/PrintRecordCard';
import { getProject } from '../api/projects';
import { typeBadge, useFleetData } from '../api/fleet';
import { NO_REASON } from '../lib/statusReason';
import { asJobId } from '../api/ids';
import { PrinterConfigCard } from './jobDetail/PrinterConfigCard';
import { EstimateCard, ActualCard } from './jobDetail/UsageCards';
import { StartTimeCard, CostCard } from './jobDetail/EditableCards';
import { JobActions } from './jobDetail/JobActions';
import { JobName } from './jobDetail/JobName';

// Job detail: header (plate, status, figures), its slicing configuration and usage, and a sidebar with the timeline,
// project/order links and the actions. The cards live in ./jobDetail/.

/** The plate preview, the job's identity and status, and its headline figures. */
function JobHeaderCard({ job, onJobChanged }: { job: ApiJobDetails; onJobChanged: (update: Partial<ApiJobDetails>) => void }) {
  const navigate = useNavigate();
  const isActive = job.status === 'printing' || job.status === 'paused';
  // The job row stays "printing" while its printer pauses: say what the printer says, as the queue does.
  const [printers] = useFleetData();
  const printer = isActive ? printers.find(p => p.id === String(job.assigned_printer?.id)) : undefined;
  const pauseReason = printer?.status === 'paused' ? (printer.statusReason ?? NO_REASON) : null;
  const thumbUrl = plateThumbnailUrl(job.uploaded_file_id, job.plate?.thumbnail_path);
  const liveTime = job.estimated_seconds_live ?? job.plate?.estimated_time ?? null;
  const liveGrams = job.filament_grams_live ?? job.plate?.filament_g ?? null;
  return (
    <div className="card jd-header">
      <div className="jd-preview">
        {thumbUrl
          ? <img src={thumbUrl} alt={`Plate ${job.plate_number}`} />
          : <span className="mono tiny muted">No preview</span>}
        {job.status === 'failed' && <div className="tone-err tone-solid jd-failed-badge">FAILED</div>}
      </div>

      <div className="jd-header-body">
        <div className="row between jd-header-top">
          <div>
            <div className="mono tiny muted">Job #{job.id}</div>
            <div className="jd-title">
              <JobName job={job} onSaved={name => onJobChanged({ name })} />
              {job.file && <span className="muted jd-filename">· {job.file.original_filename}</span>}
            </div>
          </div>
          <div className="col gap-1 jd-header-status">
            <StatusPill status={(pauseReason ? 'paused' : job.status) as StatusKey} />
            <SliceCacheMarkers job={job} />
          </div>
        </div>

        {isActive && (
          <div className="tiny muted jd-section">
            Live progress is on the{' '}
            <button className="btn ghost sm jd-inline-link" onClick={() => navigate('/queue')}>Job queue</button>
          </div>
        )}

        <div className="jd-section">
          <SaveSliceControl
            job={job}
            presliced={isPresliced(job.file?.original_filename)}
            onChange={u => onJobChanged({ save_slice: u.save_slice, save_slice_name: u.save_slice_name, slice_cache_info: u.slice_cache_info })}
          />
        </div>

        {!!job.slice_warnings?.length && (
          <div className="tint tone-text tone-warn fs-base jd-reason">
            {job.warning_held && <div>Held until you choose Print anyway or remove it.</div>}
            {job.slice_warnings.map(w => <div key={w}>Slicer warning: {w}</div>)}
          </div>
        )}

        {pauseReason && (
          <div className="tint tone-text tone-warn fs-base jd-reason" role="status">Paused: {pauseReason}</div>
        )}

        {job.block_reason && (
          <div className={`tint tone-text fs-base jd-reason ${job.status === 'failed' ? 'tone-err' : 'tone-warn'}`}>
            {job.status === 'failed' ? 'Failure Reason: ' : 'Blocked: '}{job.block_reason}
          </div>
        )}

        <div className="row gap-5 wrap">
          {liveTime != null && (
            <Kv k="Est. print" v={
              <span className="num small">
                {fmtTime(Math.round(liveTime / 60))}
                {job.estimated_seconds_live != null && <span className="muted tiny jd-live">live</span>}
              </span>
            } />
          )}
          {liveGrams != null && (
            <Kv k="Filament" v={
              <span className="num small">
                {liveGrams.toFixed(1)} g
                {job.filament_grams_live != null && <span className="muted tiny jd-live">live</span>}
              </span>
            } />
          )}
          {job.queue_position != null && <Kv k="Queue pos." v={<span className="num small">#{job.queue_position}</span>} />}
          {job.assigned_printer && (
            <Kv k="Printing on" v={
              <span className="small row gap-2">
                <PrinterThumb printerId={job.assigned_printer.id} printing={printer?.status === 'printing'} size={28} />
                <span className="elig on jd-badge">{typeBadge(job.assigned_printer.printer_type)}</span>
                {job.assigned_printer.name}
              </span>
            } />
          )}
        </div>
      </div>
    </div>
  );
}

export function JobDetailScreen() {
  const { id } = useParams();
  const navigate = useNavigate();
  const jobId = id ? asJobId(Number(id)) : null;

  const [job, setJob] = useState<ApiJobDetails | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);     // no job to show
  const [actionError, setActionError] = useState<string | null>(null);   // shown above the job, which stays on screen
  const [projectName, setProjectName] = useState<string | null>(null);
  const patch = (update: Partial<ApiJobDetails>) => setJob(prev => (prev ? { ...prev, ...update } : prev));

  useEffect(() => {
    if (jobId == null) return;
    let alive = true;
    setLoading(true);
    getJobDetails(jobId)
      .then(d => { if (alive) { setJob(d); setLoading(false); } })
      .catch(e => { if (alive) { setLoadError(String(e)); setLoading(false); } });
    return () => { alive = false; };
  }, [jobId]);

  const projectId = job?.project_id ?? null;
  useEffect(() => {
    if (projectId == null) { setProjectName(null); return; }
    let alive = true;
    getProject(projectId).then(p => { if (alive) setProjectName(p.name); }).catch(() => {});
    return () => { alive = false; };
  }, [projectId]);

  const back = <button className="btn ghost sm jd-back" onClick={() => navigate(-1)}>{Icons.chevL} Back</button>;

  if (loading) return <div className="tiny muted list-loading" role="status">Loading…</div>;

  if (!job) {
    return (
      <div className="col gap-3">
        {back}
        <div className="notice err">{loadError ?? 'Job not found'}</div>
      </div>
    );
  }

  return (
    <div className="col gap-4">
      {back}
      {actionError && <div className="notice err" role="alert">{actionError}</div>}

      <div className="layout-main-sidebar jd-layout">
        <div className="col gap-4">
          <JobHeaderCard job={job} onJobChanged={patch} />

          {/* Make/model targets: any printer of these models may take the job, including ones added later */}
          {job.model_targets.length > 0 && (
            <div className="card jd-card" data-testid="model-targets">
              <div className="jd-card-title">Any printer of</div>
              <div className="row gap-2 wrap">
                {job.model_targets.map(t => <span key={t.model_uuid ?? 'any'} className="elig on">{t.model_label ?? t.model_uuid}</span>)}
              </div>
              {job.printer_configs.length === 0 && (
                <div className="tiny muted jd-note">No printer of this model is set up yet — the job waits for one.</div>
              )}
            </div>
          )}

          {job.printer_configs.length > 0 && (
            <div className="card jd-card">
              <div className="jd-card-title">
                Slicing configuration
                <span className="muted small jd-title-sub">
                  {job.printer_configs.length} eligible printer{job.printer_configs.length === 1 ? '' : 's'}
                </span>
              </div>
              <div className="col gap-3">
                {job.printer_configs.map(cfg => (
                  <PrinterConfigCard key={cfg.printer_id} cfg={cfg} isAssigned={cfg.printer_id === job.assigned_printer_id} />
                ))}
              </div>
            </div>
          )}

          <EstimateCard job={job} />
          <ActualCard job={job} />
          <StartTimeCard job={job} onSaved={notBefore => patch({ not_before: notBefore })} />
          <CostCard job={job} onSaved={cost => patch({ filament_cost: cost })} onError={setActionError} />

          {job.plate_closeout?.snapshot === true && (
            <div className="card jd-card">
              <div className="jd-card-title">Plate at closeout</div>
              <a href={closeoutSnapshotUrl(job.id)} target="_blank" rel="noreferrer">
                <img className="jd-snapshot" src={closeoutSnapshotUrl(job.id)} alt="Plate snapshot: each object coloured by its closeout result" />
              </a>
            </div>
          )}

          {job.print_record && <PrintRecordCard record={job.print_record} />}

          <SliceCacheDebug info={job.slice_cache_info} />
        </div>

        <div className="col gap-4">
          <JobActions job={job} onJobChanged={next => setJob(prev => ({ ...next,
            // an action's reply carries no plate place: keep the one the page loaded with
            project_plate_number: next.project_plate_number ?? prev?.project_plate_number ?? null,
            project_plate_count: next.project_plate_count ?? prev?.project_plate_count ?? null }))} onError={setActionError} />

          <div className="card jd-side-card">
            <div className="tag-key jd-side-title">Timeline</div>
            <div className="col gap-2">
              <div className="row between"><span className="small muted">Created</span><span className="num small">{job.created_at.slice(0, 10)}</span></div>
              <div className="row between"><span className="small muted">Updated</span><span className="num small">{job.updated_at.slice(0, 10)}</span></div>
            </div>
          </div>

          <div className="card jd-side-card">
            <div className="tag-key jd-side-title">Project</div>
            <JobProjectControl
              jobId={job.id}
              projectId={projectId}
              projectName={projectName}
              onChanged={updated => {
                patch({ project_id: updated.project_id, order_id: updated.order_id });
                // the plate's place in its project changes with the project: only the details read carries it
                getJobDetails(job.id).then(setJob).catch(e => setActionError(String(e)));
              }}
            />
          </div>

          {job.order_id != null && (
            <div className="card jd-side-card">
              <div className="tag-key jd-side-title">Order</div>
              <button className="btn ghost sm w-full jd-start" onClick={() => navigate('/orders')}>
                {Icons.orders} View order #{job.order_id}
              </button>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
