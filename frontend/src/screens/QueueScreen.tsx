import React, { useState, useMemo } from 'react';
import { NO_REASON } from '../lib/statusReason';
import { plateLabel } from '../lib/plateLabel';
import { fmtTime } from '../data/helpers';
import { Empty, ListState, LoadError, PrinterThumb } from '../components/ui';
import { Icons } from '../components/icons';
import { useQueue, useFilePlates, cancelJob, unblockJob, reorderJob, listJobHistory, type ApiHistoryJob } from '../api/queue';
import { useResource } from '../api/resource';
import { LateReportModal } from '../components/JobResults';
import { needsResults } from '../lib/jobResults';
import { FinishedJobCard } from './queue/FinishedJobCard';
import { useFleetData } from '../api/fleet';
import { useProjects } from '../api/projects';
import { QueuePools } from '../components/QueuePools';
import { ActiveTimeblockBanner } from './queue/ActiveTimeblockBanner';
import { apiFetch } from '../api/client';
import { DisplayJob, needsPlateClear, printersToClear, sortJobs, SORT_LABELS, type SortKey } from './queue/model';
import { ReadyForWorkButton } from './fleet/PrinterTile';
import { FilterChip, SummaryStat } from './queue/widgets';
import { JobCardRich } from './queue/JobCardRich';
import { JobDetailPanel } from './queue/JobDetailPanel';
import type { JobId } from '../api/ids';

// ---- QueueScreen ----
type FilterKey = 'all' | 'active' | 'queued' | 'done' | 'failed';

/** Not started yet. A sliced job is parked until a printer is ready for it, so it is still in the queue. */
const isWaiting = (status: string) => status === 'queued' || status === 'blocked' || status === 'sliced';

/** Recent finished jobs: GET /queue (the live list) leaves completed ones out. */
const getFinishedJobs = () => listJobHistory(100, 'complete,failed');
const NO_FINISHED: ApiHistoryJob[] = [];

export function QueueScreen() {
  const [filter, setFilter] = useState<FilterKey>('all');
  const [selectedJobId, setSelectedJobId] = useState<number | null>(null);
  const [laminusDown, setLaminusDown] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);

  const [sortKey, setSortKey] = useState<SortKey>('queue');
  const { jobs: rawJobs, refetch, status: loadStatus, error: loadError } = useQueue();
  const [printers, refetchFleet] = useFleetData();
  // Re-derive time-based state (the clear-plate grace window) even when no frame arrives.
  const [now, setNow] = useState(() => Date.now());
  React.useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 15_000);
    return () => clearInterval(t);
  }, []);

  React.useEffect(() => {
    let alive = true;
    function poll() {
      apiFetch('/api/v1/laminus/catalog/status')
        .then(r => r.ok ? r.json() : Promise.reject(new Error('laminus catalog status unavailable')))
        .then((d: { laminus: unknown }) => { if (alive) setLaminusDown(d.laminus === null); })
        .catch(() => { if (alive) setLaminusDown(true); });
    }
    poll();
    const id = setInterval(poll, 30000);
    return () => { alive = false; clearInterval(id); };
  }, []);

  // Collect unique file IDs to load plate metadata
  const fileIds = useMemo(() => [...new Set(rawJobs.map(j => j.uploaded_file_id))], [rawJobs]);
  const { getPlate, getFileName } = useFilePlates(fileIds);

  const { projects, refetch: refetchProjects } = useProjects();
  const projectNames = useMemo(() => new Map(projects.map(p => [p.id, p.name])), [projects]);
  const [poolNames, setPoolNames] = useState<Map<number, string>>(new Map());

  // Map ApiJob → DisplayJob
  const jobs: DisplayJob[] = useMemo(() => {
    const mapped = rawJobs.map(j => {
      const plate = getPlate(j.uploaded_file_id, j.plate_number);
      const fileName = getFileName(j.uploaded_file_id);

      // Prefer job-level estimate (from test-slice) over plate metadata
      const estTime = Math.round(
        ((j.estimate_status === 'done' && j.estimate_seconds != null
          ? j.estimate_seconds
          : plate?.estimated_time) ?? 0) / 60
      );
      const filamentG =
        j.estimate_status === 'done' && j.estimate_filament_grams != null
          ? j.estimate_filament_grams
          : (plate?.filament_g ?? 0);

      let elapsed = 0;
      let progress = 0;
      let layer: { now: number; total: number } | null = null;
      let printerName: string | null = null;
      let clearPlate = false;
      let pauseReason: string | null = null;
      if (j.status === 'printing' || j.status === 'paused') {
        const printer = printers.find(p => p.id === String(j.assigned_printer_id));
        clearPlate = needsPlateClear(j, printer, now);
        if (printer) {
          progress = printer.progress ?? 0;
          layer = printer.layer ?? null;
          elapsed = estTime - (printer.timeRemaining ?? 0);
          printerName = printer.name ?? null;
          // The job row stays "printing" while the printer pauses (a tangle, a runout): show what the printer says.
          if (printer.status === 'paused') pauseReason = printer.statusReason ?? NO_REASON;
        }
      }

      // sliced = gcode ready; statuses where slicing hasn't happened or failed
      const sliced = ['sliced', 'uploading', 'printing', 'paused'].includes(j.status);

      return {
        id: String(j.id),
        rawId: j.id,
        fileName: fileName ?? null,
        projectId: j.project_id,
        projectName: j.project_id != null ? (projectNames.get(j.project_id) ?? `Project #${j.project_id}`) : null,
        poolName: j.pool_group_id != null ? (poolNames.get(j.pool_group_id) ?? 'group') : null,
        sliceCache: {
          status: j.status, save_slice: j.save_slice ?? false, sliced_version_id: j.sliced_version_id ?? null,
          slice_cache_info: j.slice_cache_info ?? null,
        },
        plateName: plateLabel(j),
        status: pauseReason ? 'paused' : j.status,
        blockReason: j.block_reason ?? null,
        waitingReason: j.waiting_reason ?? null,
        notBefore: j.not_before,
        materials: j.materials ?? [],
        eligiblePrinters: j.eligible_printers ?? [],
        estTime,
        filamentG,
        elapsed,
        progress,
        layer,
        sliced,
        queuePosition: j.queue_position ?? 0,
        ordinalRank: 0,   // filled in after sort below
        fileId: j.uploaded_file_id,
        thumbnailPath: plate?.thumbnail_path ?? null,
        printerName,
        lowStockWarning: j.low_stock_warning ?? null,
        createdAt: j.created_at,
        printerId: j.assigned_printer_id != null ? String(j.assigned_printer_id) : null,
        clearPlate,
        pauseReason,
      };
    });
    // The rank is the job's place in the real queue, whatever display order is picked.
    const queueable = sortJobs(mapped, 'queue').filter(j => isWaiting(j.status));
    return sortJobs(mapped, sortKey).map(job => {
      const rank = queueable.findIndex(j => j.id === job.id);
      return { ...job, ordinalRank: rank >= 0 ? rank + 1 : 0 };
    });
  }, [rawJobs, getPlate, getFileName, printers, poolNames, now, sortKey, projectNames]);

  const toClear = useMemo(() => printersToClear(printers, rawJobs), [printers, rawJobs]);
  const afterClear = () => { refetchFleet(); refetch(); };

  const { data: finished, refetch: refetchFinished, status: finishedStatus, error: finishedError } =
    useResource(getFinishedJobs, NO_FINISHED);
  const [reportingId, setReportingId] = useState<JobId | null>(null);
  // A job that finishes leaves the queue, and a plate-clear can record its results: reread when either happens.
  const finishedKey = `${rawJobs.map(j => `${j.id}:${j.status}`).join()}|${toClear.map(p => p.id).join()}`;
  const seenKey = React.useRef(finishedKey);
  React.useEffect(() => {
    if (seenKey.current === finishedKey) return;
    seenKey.current = finishedKey;
    refetchFinished();
  }, [finishedKey, refetchFinished]);
  const toReport = finished.filter(needsResults);
  const completed = finished.filter(j => j.status === 'complete');
  const shownFinished = filter === 'all' ? toReport : filter === 'done' ? completed : NO_FINISHED;
  const finishedCards = shownFinished.map(j => (
    <FinishedJobCard key={j.id} job={j} busy={reportingId !== null} onReport={() => setReportingId(j.id)} />
  ));

  const filtered = jobs.filter(j => {
    if (filter === 'all') return true;
    if (filter === 'active') return j.status === 'printing' || j.status === 'paused' || j.status === 'slicing' || j.status === 'uploading';
    if (filter === 'queued') return isWaiting(j.status);
    if (filter === 'done') return false;     // listed from history below
    if (filter === 'failed') return j.status === 'failed';
    return true;
  });

  const totals = {
    active: jobs.filter(j => ['printing', 'paused', 'slicing', 'uploading'].includes(j.status)).length,
    queued: jobs.filter(j => isWaiting(j.status)).length,
    done: completed.length,
    failed: jobs.filter(j => j.status === 'failed').length,
    timeLeft: jobs.filter(j => isWaiting(j.status)).reduce((acc, j) => acc + j.estTime, 0),
  };

  const selectedJob = selectedJobId != null ? jobs.find(j => j.rawId === selectedJobId) ?? null : null;

  const showStats = filter === 'all';

  const showStatusPill = (job: DisplayJob) => {
    if (job.clearPlate) return true;
    if (filter === 'all') return job.status === 'printing' || job.status === 'paused';
    return true;
  };

  // A rejected cancel/unblock/reorder used to be logged and nothing else: the job just stayed put and the
  // operator couldn't tell whether the click had done anything. Say what failed until the next action.
  async function runJobAction(what: string, jobId: JobId, action: () => Promise<unknown>, onDone?: () => void) {
    setActionError(null);
    try {
      await action();
      onDone?.();
      refetch();
    } catch (err) {
      console.error(`Failed to ${what} job:`, err);
      setActionError(`Failed to ${what} job #${jobId}: ${err instanceof Error ? err.message : String(err)}`);
    }
  }

  const handleCancel = (jobId: JobId) =>
    runJobAction('cancel', jobId, () => cancelJob(jobId), () => { if (selectedJobId === jobId) setSelectedJobId(null); });

  const handleUnblock = (jobId: JobId) => runJobAction('unblock', jobId, () => unblockJob(jobId));

  const handleReorder = (jobId: JobId, action: 'promote' | 'demote' | 'front' | 'back') =>
    runJobAction('reorder', jobId, () => reorderJob(jobId, action));

  return (
    <div
      className="screen-grid queue-grid"
      data-selected={selectedJob ? 'true' : 'false'}
    >
      <div>
        {/* Summary strip — only shown for "all" filter */}
        {showStats && (
          <div className="row gap-3" style={{ marginBottom: 16, flexWrap: 'wrap' }}>
            <SummaryStat
              label="In progress"
              value={totals.active}
              sub="printing or slicing"
            />
            <SummaryStat
              label="In queue"
              value={totals.queued}
              sub="ready when free"
            />
            <SummaryStat
              label="Queue time"
              value={totals.timeLeft > 0 ? fmtTime(totals.timeLeft) : '—'}
              sub="serial est."
              mono
            />
          </div>
        )}

        {actionError && (
          <div className="tone-err tint tone-text" role="alert" style={{ padding: '10px 14px', marginBottom: 14, borderRadius: 6, fontSize: 13, display: 'flex', alignItems: 'center', gap: 8 }}>
            <span className="grow">{actionError}</span>
            <button className="btn ghost icon sm" aria-label="Dismiss" onClick={() => setActionError(null)}>{Icons.x}</button>
          </div>
        )}

        {loadStatus === 'error' && <LoadError what="the queue" error={loadError} onRetry={refetch} />}

        {toClear.length > 0 && (
          <div className="notice warn plates-to-clear" data-testid="plates-to-clear">
            <span className="small plates-to-clear-title">
              <strong>{toClear.length === 1 ? '1 plate' : `${toClear.length} plates`} to clear</strong> before {toClear.length === 1 ? 'that printer takes' : 'those printers take'} more work
            </span>
            <div className="row gap-3 wrap">
              {toClear.map(p => (
                <span key={p.id} className="row gap-2">
                  <PrinterThumb printerId={p.id} size={28} />
                  <span className="small plates-to-clear-name">{p.nickname}</span>
                  <ReadyForWorkButton printerId={p.id} refetchFleet={afterClear} primary={false} />
                </span>
              ))}
            </div>
          </div>
        )}

        <QueuePools refreshKey={rawJobs} onPools={ps => setPoolNames(new Map(ps.map(p => [p.group_id, p.name])))} />

        <ActiveTimeblockBanner />
        {/* Laminus health banner */}
        {laminusDown && (
          <div className="tone-warn tint" style={{ padding: '10px 14px', marginBottom: 14, borderRadius: 6, display: 'flex', alignItems: 'center', gap: 8 }}>
            <span style={{ color: 'var(--warn)', fontSize: 15 }}>⚠</span>
            <span className="small" style={{ color: 'var(--text-1)' }}>
              <strong>Laminus sidecar is unreachable.</strong> Slicing is paused — queued jobs will be blocked until the sidecar comes back online.
            </span>
          </div>
        )}

        {/* Filter + actions */}
        <div className="row between wrap" style={{ marginBottom: 14 }}>
          <div className="row gap-2 wrap">
            <FilterChip active={filter === 'all'} onClick={() => setFilter('all')}>
              All{' '}
              <span className="num muted" style={{ marginLeft: 4 }}>
                {jobs.length}
              </span>
            </FilterChip>
            {filter !== 'queued' && filter !== 'done' && (
              <FilterChip
                active={filter === 'active'}
                onClick={() => setFilter('active')}
                ariaLabel="Active"
              >
                Active
              </FilterChip>
            )}
            <FilterChip
              active={filter === 'queued'}
              onClick={() => setFilter('queued')}
              ariaLabel="Queued"
            >
              Queued
            </FilterChip>
            <FilterChip active={filter === 'done'} onClick={() => setFilter('done')}>
              Done{' '}
              <span className="num muted" style={{ marginLeft: 4 }}>
                {totals.done}
              </span>
            </FilterChip>
            {totals.failed > 0 && (
              <FilterChip active={filter === 'failed'} onClick={() => setFilter('failed')}>
                Failed <span className="num muted" style={{ marginLeft: 4 }}>{totals.failed}</span>
              </FilterChip>
            )}
          </div>
          <label className="row gap-2 small muted">
            <span className="ico-wrap" aria-hidden>{Icons.sort}</span>
            <select className="select sort-select" aria-label="Sort" value={sortKey}
                    onChange={e => setSortKey(e.target.value as SortKey)}>
              {(Object.keys(SORT_LABELS) as SortKey[]).map(k => <option key={k} value={k}>{SORT_LABELS[k]}</option>)}
            </select>
          </label>
        </div>

        {(filter === 'all' || filter === 'done') && finishedStatus === 'error' && (
          <LoadError what="finished jobs" error={finishedError} onRetry={refetchFinished} />
        )}
        {filter === 'all' && toReport.length > 0 && (
          <section className="col" aria-label="Results to report" style={{ gap: 8, marginBottom: 18 }}>
            <h2 className="finished-jobs-title">
              {toReport.length === 1 ? '1 print' : `${toReport.length} prints`} to report
            </h2>
            {finishedCards}
          </section>
        )}
        {/* Reread on close (saved or not): a refused save means the card is out of date. */}
        {reportingId !== null && (
          <LateReportModal jobId={reportingId} onClose={() => { setReportingId(null); refetchFinished(); }}
                           onSaved={refetch} />
        )}

        {/* Job list */}
        <div className="col" style={{ gap: 8 }}>
          {filter === 'done' && finishedCards}
          {filtered.map((job, i) => (
            <JobCardRich
              key={job.id}
              job={job}
              position={i + 1}
              selected={selectedJobId === job.rawId}
              showStatus={showStatusPill(job)}
              onClick={() => setSelectedJobId(selectedJobId === job.rawId ? null : job.rawId)}
              onRemove={() => void handleCancel(job.rawId)}
              onPlateCleared={afterClear}
            />
          ))}
          {filtered.length === 0 && shownFinished.length === 0 && (
            <ListState status={filter === 'done' ? finishedStatus : loadStatus} what="the queue"
                       empty={<Empty title="Nothing here" sub="Try a different filter or add a new job." icon={Icons.queue} />} />
          )}
        </div>
      </div>

      {selectedJob && (
        <JobDetailPanel
          job={selectedJob}
          onClose={() => setSelectedJobId(null)}
          onCancel={id => void handleCancel(id)}
          onUnblock={id => void handleUnblock(id)}
          onReorder={(jobId, action) => void handleReorder(jobId, action)}
          onProjectChanged={() => { refetch(); refetchProjects(); }}
        />
      )}
    </div>
  );
}
