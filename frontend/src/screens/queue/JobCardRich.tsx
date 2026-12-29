// Queue: one job as a card in the list.
import { useEffect, useRef, useState } from 'react';
import { SliceCacheMarkers } from '../../components/SliceCache';
import { fmtTime, matColor } from '../../data/helpers';
import { PrinterThumb, StatusPill, Progress, MaterialChip, Kv } from '../../components/ui';
import { StlPreview } from '../../components/StlPreview';
import { Icons } from '../../components/icons';
import { plateThumbnailUrl } from '../../api/queue';
import type { StatusKey } from '../../data/types';
import { startsIn } from '../../lib/schedule';
import { StartsIn } from './widgets';
import { ReadyForWorkButton } from '../fleet/PrinterTile';
import { DisplayJob, getErrorCategory, getErrorMessage } from './model';

// Nothing that has been sent to a printer: cancelling a printing or paused job stops the hardware, so those stay in the
// detail panel, with slicing and uploading, which are about to become them. A sliced job is only claimed for a printer.
const REMOVABLE = ['queued', 'blocked', 'failed', 'sliced'];

// ---- JobCardRich ----
export function JobCardRich({
  job,
  position,
  selected,
  onClick,
  showStatus,
  onRemove,
  onPlateCleared,
}: {
  job: DisplayJob;
  position: number;
  selected: boolean;
  onClick: () => void;
  showStatus: boolean;
  /** Remove the job from the queue (cancel) straight from the card; offered only for a job that hasn't been sent to a printer. */
  onRemove?: () => void;
  /** After the inline "Ready for new work" on a finished print (`job.clearPlate`). */
  onPlateCleared?: () => void;
}) {
  const [confirming, setConfirming] = useState(false);
  const removable = onRemove !== undefined && REMOVABLE.includes(job.status);
  // A job that leaves the removable set drops an open confirm, so it can't come back by itself later.
  if (confirming && !removable) setConfirming(false);
  const trashRef = useRef<HTMLButtonElement>(null);
  const refocus = useRef(false);
  useEffect(() => {
    if (!confirming && refocus.current) { refocus.current = false; trashRef.current?.focus(); }
  }, [confirming]);
  const keep = () => { refocus.current = true; setConfirming(false); };
  // A finished print still marked printing isn't live work: no remaining time or progress bar, a clear-plate cue instead.
  const isActive = (job.status === 'printing' || job.status === 'paused') && !job.clearPlate;
  const isFailed = job.status === 'failed';
  const isBlocked = job.status === 'blocked';
  const thumbUrl = plateThumbnailUrl(job.fileId, job.thumbnailPath);

  return (
    <div
      className={`card${selected ? '' : isFailed ? ' tone-err edge-strong ring' : isBlocked ? ' tone-warn edge-strong ring' : ''}`}
      onClick={onClick}
      style={{
        padding: 0,
        cursor: 'pointer',
        overflow: 'hidden',
        borderColor: selected ? 'var(--accent)' : undefined,
        boxShadow: selected ? 'inset 0 0 0 1px var(--accent)' : undefined,
      }}
    >
      <div className="row gap-4" style={{ padding: 14 }}>
        {/* plate thumbnail */}
        <div
          style={{
            width: 80, height: 80, flexShrink: 0,
            background: `linear-gradient(135deg, var(--bg-1), var(--bg-2))`,
            borderRadius: 0,
            border: '1px solid var(--border-2)',
            display: 'grid', placeItems: 'center',
            overflow: 'hidden',
          }}
        >
          {thumbUrl ? (
            <img src={thumbUrl} alt={job.plateName}
                 style={{ width: '100%', height: '100%', objectFit: 'cover' }} />
          ) : job.fileName?.toLowerCase().endsWith('.stl') ? (
            <StlPreview fileId={job.fileId} size={80} />
          ) : (
            <span style={{
              color: 'rgba(255,255,255,0.5)',
              fontFamily: 'var(--font-mono)', fontSize: 10,
            }}>#{position}</span>
          )}
        </div>

        {/* content */}
        <div className="col" style={{ flex: 1, minWidth: 0, gap: 8 }}>
          {/* The name truncates and the controls wrap under it, so a phone never loses the remove button off the card */}
          <div className="row between wrap">
            <div className="queue-card-title">
              <div className="row gap-2" style={{ alignItems: 'baseline' }}>
                <span className="mono tiny muted">#{job.rawId}</span>
                <div style={{ fontSize: 15, fontWeight: 500 }}>{job.plateName}</div>
              </div>
              {job.fileName && (
                <div className="tiny muted" style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                  {job.fileName}
                </div>
              )}
              {job.projectName && (
                <div className="tiny" style={{ color: 'var(--accent-hi)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}
                     title={`Project: ${job.projectName}`}>
                  {Icons.layers} {job.projectName}{job.poolName && ` · pool ${job.poolName}`}
                </div>
              )}
            </div>
            <div className="row gap-2 queue-card-controls">
              <SliceCacheMarkers job={job.sliceCache} />
              {(showStatus || isFailed) && <StatusPill status={(job.clearPlate ? 'clear_plate' : job.status) as StatusKey} />}
              {removable && (confirming ? (
                <span className="row gap-1" onClick={e => e.stopPropagation()} role="group" aria-label="Confirm removal"
                      onKeyDown={e => { if (e.key === 'Escape') keep(); }}>
                  <button className="btn sm" style={{ color: 'var(--err)' }} autoFocus
                          onClick={() => { setConfirming(false); onRemove(); }}>
                    {Icons.trash} Remove
                  </button>
                  <button className="btn ghost sm" onClick={keep}>Keep</button>
                </span>
              ) : (
                <button ref={trashRef} className="btn ghost icon sm" title="Remove from queue"
                        aria-label={`Remove ${job.plateName} from queue`}
                        onClick={e => { e.stopPropagation(); setConfirming(true); }}>
                  {Icons.trash}
                </button>
              ))}
            </div>
          </div>

          <div className="row gap-5 wrap" style={{ marginTop: 4, rowGap: 8 }}>
            {job.materials.length > 0 && (
              <Kv k="Material" v={
                <div className="row gap-1">
                  {job.materials.map(m => <MaterialChip key={m} material={m} color={matColor(m)} />)}
                </div>
              } />
            )}
            {job.eligiblePrinters.length > 0 && (
              <Kv k="Eligible" v={
                <span className="row gap-1 wrap">
                  {job.eligiblePrinters.map(p => (
                    <span key={p.id} className="pill idle">{p.name}</span>
                  ))}
                </span>
              } />
            )}
            {job.estTime > 0 && (
              <Kv k="Est. print" v={<span className="num">{fmtTime(job.estTime)}</span>} />
            )}
            {isActive ? (
              <Kv
                k="Remaining"
                v={
                  <span className="num" style={{ color: 'var(--accent-hi)' }}>
                    {fmtTime(Math.max(0, job.estTime - job.elapsed))}
                  </span>
                }
              />
            ) : null}
            {!isActive && !isFailed && (job.status === 'queued' || isBlocked) && startsIn(job.notBefore) && (
              <Kv k="Starts" v={<StartsIn iso={job.notBefore!} />} />
            )}
            {job.clearPlate && job.printerName && (
              <Kv k="Printer" v={<span className="small row gap-2">{job.printerId && <PrinterThumb printerId={job.printerId} size={24} />}{job.printerName} · print ended</span>} />
            )}
            {!isActive && !isFailed && !job.clearPlate && (
              <Kv k="Slicing" v={
                isBlocked && job.blockReason?.toLowerCase().includes('slice')
                  ? <span className="text-err">failed</span>
                  : isBlocked
                    ? <span className="text-warn">blocked</span>
                    : job.waitingReason
                      ? <span className="text-warn" data-testid="waiting-reason">{job.waitingReason.toLowerCase()}</span>
                      : job.sliced
                        ? 'ready'
                        : <span title="Will slice when a printer claims this job">on claim</span>
              } />
            )}
            {isActive && job.printerName && (
              <Kv k="Printer" v={<span className="small row gap-2">{job.printerId && <PrinterThumb printerId={job.printerId} printing={job.status === 'printing'} size={24} />}{job.printerName}</span>} />
            )}
          </div>

          {isActive && (
            <div style={{ marginTop: 4 }}>
              <Progress value={job.progress} />
            </div>
          )}
          {job.clearPlate && job.printerId && (
            <div className="row gap-3">
              <ReadyForWorkButton printerId={job.printerId} refetchFleet={() => onPlateCleared?.()} primary={false} />
              <span className="tiny muted">Clear the plate, then mark the printer ready.</span>
            </div>
          )}
        </div>
      </div>

      {/* Error / Blocked strip — visible without opening the panel */}
      {isBlocked && job.blockReason && (
        <AlertStrip tone="warn" title="Blocked / Waiting" message={job.blockReason} />
      )}
      {job.pauseReason && (
        <AlertStrip tone="warn" title="Paused" message={job.pauseReason} />
      )}
      {isFailed && (
        <AlertStrip tone="err" title={getErrorCategory(job.blockReason)} message={getErrorMessage(job.blockReason)} />
      )}
      {!isBlocked && !isFailed && !job.pauseReason && job.lowStockWarning && (
        <AlertStrip tone="warn" title="Low filament" message={job.lowStockWarning.message} />
      )}
    </div>
  );
}

/** The coloured strip under a card that explains a blocked/failed/low-stock job without opening the panel. */
function AlertStrip({ tone, title, message }: { tone: 'warn' | 'err'; title: string; message: React.ReactNode }) {
  return (
    <div className={`tone-${tone} tint-bg edge-top`} style={{ padding: '10px 14px', display: 'flex', flexDirection: 'column', gap: 4 }}>
      <div className="row gap-1" style={{
        color: `var(--${tone})`, fontSize: 11, fontWeight: 600, textTransform: 'uppercase', letterSpacing: '0.05em', alignItems: 'center',
      }}>
        <span style={{ display: 'inline-flex', color: `var(--${tone})` }}>{Icons.alert}</span>
        <span>{title}</span>
      </div>
      <span className="tiny" style={{ color: 'var(--text-1)', lineHeight: 1.4, wordBreak: 'break-word' }}>{message}</span>
    </div>
  );
}
