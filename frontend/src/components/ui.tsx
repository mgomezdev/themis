import React from 'react';
import { Icons } from './icons';
import type { StatusKey } from '../data/types';
import { fmtClock } from '../data/helpers';
import { withKeyParam } from '../api/client';
import { useMediaQuery } from './useMediaQuery';
import { describeColor, parseColor, swatchBackground } from '../lib/filamentColor';
import { requestResync, type LoadStatus } from '../api/resource';

const STATUS_MAP: Record<string, [string, string]> = {
  printing:    ['info',   'Printing'],
  queued:      ['idle',   'Queued'],
  waiting:     ['idle',   'Waiting'],
  claiming:    ['info',   'Claiming'],
  slicing:     ['info',   'Slicing…'],
  uploading:   ['info',   'Uploading'],
  paused:      ['warn',   'Paused'],
  error:       ['err',    'Error'],
  offline:     ['idle',   'Offline'],
  idle:        ['ok',     'Idle'],
  ready:       ['ok',     'Ready'],
  complete:    ['ok',     'Complete'],
  hold:        ['warn',   'On hold'],
  in_progress: ['info',   'In progress'],
  partial:     ['warn',   'Partial'],
  blocked:     ['warn',   'Blocked'],
  failed:      ['err',    'Failed'],
  clear_plate: ['warn',   'Clear plate'],
};

export function StatusPill({ status, label }: { status: StatusKey; label?: string }) {
  const [cls, txt] = STATUS_MAP[status] ?? ['idle', status];
  return <span className={`pill ${cls}`}><span className="dot" />{label ?? txt}</span>;
}

export function Progress({ value = 0, tone, large }: { value?: number; tone?: string; large?: boolean }) {
  const cls = tone === 'warn' ? 'warn' : tone === 'err' ? 'err' : '';
  return (
    <div className={`progress ${cls} ${large ? 'lg' : ''}`}>
      <div className="bar" style={{ '--p': `${Math.max(0, Math.min(100, value))}%` } as React.CSSProperties} />
    </div>
  );
}

/** A filament color chip: solid for one hex, stripes for a multi-color, a blend for a gradient, neutral with the name as its title for
 *  a named color (filamentColor.ts). */
export function Swatch({ color, large }: { color: string | null | undefined; large?: boolean }) {
  const background = swatchBackground(color);
  return (
    <span className={`swatch ${large ? 'lg' : ''}`} data-color-kind={parseColor(color)?.kind}
          title={describeColor(color) ?? undefined} style={background ? { '--c': background } as React.CSSProperties : undefined} />
  );
}

export function MaterialChip({ material, color }: { material: string; color: string }) {
  return (
    <span className="row gap-2" style={{ fontSize: 12 }}>
      <Swatch color={color} />
      <span>{material}</span>
    </span>
  );
}

const SNAPSHOT_INTERVAL_MS = 2000;

const cameraImageStyle: React.CSSProperties = {
  position: 'absolute', inset: 0, width: '100%', height: '100%', objectFit: 'cover', display: 'block',
};

function SnapshotFeed({ printerId, interval }: { printerId: string; interval: number }) {
  const [visible, setVisible] = React.useState<number | null>(null);
  const [pending, setPending] = React.useState<number | null>(0);
  const next = React.useRef(1);

  React.useEffect(() => {
    if (pending !== null) return;
    const timer = setTimeout(() => setPending(next.current++), interval);
    return () => clearTimeout(timer);
  }, [interval, pending]);

  // Promote the same decoded image so no-store snapshots are fetched only once per frame.
  return [visible, pending].map(frame => frame === null ? null : (
    <img
      key={frame}
      src={withKeyParam(`/api/v1/printers/${printerId}/snapshot?t=${frame}`)}
      style={frame === visible ? cameraImageStyle : { ...cameraImageStyle, visibility: 'hidden' }}
      onLoad={frame === pending ? () => {
        setVisible(frame);
        setPending(null);
      } : undefined}
      onError={frame === pending ? () => setPending(null) : undefined}
      alt=""
    />
  ));
}

function CameraTileFeed({ printerId, interval, stream }: { printerId: string; interval: number; stream: boolean }) {
  const [streamFailed, setStreamFailed] = React.useState(false);
  return stream && !streamFailed
    ? <img src={withKeyParam(`/api/v1/printers/${printerId}/camera`)} style={cameraImageStyle} data-live-camera onError={() => setStreamFailed(true)} alt="" />
    : <SnapshotFeed printerId={printerId} interval={interval} />;
}

/** The printer model's picture, served by the printer's plugin (`GET /printers/{id}/image`), or `fallback` when there is none (no
 * plugin image, plugin disabled/removed). While `printing` it asks for the moving version (the server sends the still when the
 * model has none), unless the browser asks for reduced motion. Makes no camera requests. */
function ModelPicture({ printerId, printing, fallback }: {
  printerId: string | number; printing: boolean; fallback: React.ReactElement;
}) {
  // The id whose image failed: a new printerId shows its image again. Kept as state (not reset in an effect) because a
  // mount-time reset effect can run after an early `error` event and wipe it.
  const [failedFor, setFailedFor] = React.useState<string | number | null>(null);
  const reducedMotion = useMediaQuery('(prefers-reduced-motion: reduce)');
  if (failedFor === printerId) return fallback;
  const query = printing && !reducedMotion ? '?animated=true' : '';
  return <img src={withKeyParam(`/api/v1/printers/${printerId}/image${query}`)} alt="" className="printer-picture"
              onError={() => setFailedFor(printerId)} />;
}

/** The model's picture filling a card's media area (Fleet's Image mode); a generic printer icon when there is none. */
export function PrinterImage({ printerId, printing = false }: { printerId: string; printing?: boolean }) {
  return (
    <div className="video printer-image" data-testid="printer-image">
      <ModelPicture printerId={printerId} printing={printing}
        fallback={<span data-testid="printer-image-fallback">
          {React.cloneElement(Icons.printer, { size: 56 } as React.SVGProps<SVGSVGElement>)}
        </span>} />
    </div>
  );
}

/** The model's picture as a small square beside a printer's name. Decorative: the name is always next to it. */
export function PrinterThumb({ printerId, printing = false, size = 32, fallback }: {
  printerId: string | number; printing?: boolean; size?: number;
  /** Shown instead of the generic printer icon when the model has no picture. */
  fallback?: React.ReactElement;
}) {
  return (
    <span className="printer-thumb" data-testid="printer-thumb" aria-hidden="true" style={{ width: size, height: size }}>
      <ModelPicture printerId={printerId} printing={printing}
        fallback={fallback ?? React.cloneElement(Icons.printer, { size: Math.round(size * 0.6) } as React.SVGProps<SVGSVGElement>)} />
    </span>
  );
}

export function VideoTile({
  live = true,
  status,
  time,
  printerId,
  intervalMs,
  noSnapshotsWhileIdle,
  stream = false,
  statusPill = true,
}: {
  live?: boolean;
  status?: StatusKey;
  time?: number;
  printerId?: string;
  intervalMs?: number;
  noSnapshotsWhileIdle?: boolean;
  stream?: boolean;
  /** Overlay the status pill; off where the card around the tile already shows it. */
  statusPill?: boolean;
}) {
  const paused = noSnapshotsWhileIdle && status !== 'printing';
  return (
    <div className="video">
      <div className="feed-scene" />
      <div className="feed-noise" />
      {live && printerId && !paused && (
        <CameraTileFeed key={printerId} printerId={printerId} interval={intervalMs ?? SNAPSHOT_INTERVAL_MS} stream={stream} />
      )}
      {time != null && <div className="feed-time mono">{fmtClock(time)}</div>}
      {status && statusPill && (
        <div style={{ position: 'absolute', top: 8, right: 8, zIndex: 3 }}>
          <StatusPill status={status} />
        </div>
      )}
    </div>
  );
}

export function Card({ children, className = '', ...rest }: React.HTMLAttributes<HTMLDivElement>) {
  return <div className={`card ${className}`} {...rest}>{children}</div>;
}

/** The one header: `section` (17px) inside a screen, `page` (20px) for a whole page such as a settings page. */
export function SectionHeader({ title, sub, actions, level = 'section', className = '' }: {
  title: React.ReactNode; sub?: string; actions?: React.ReactNode; level?: 'section' | 'page'; className?: string;
}) {
  return (
    <div className={`row between section-header ${level} ${className}`}>
      <div className="section-header-title min-0">
        <h2>{title}</h2>
        {sub && <div className="muted small">{sub}</div>}
      </div>
      {actions && <div className="row gap-2 section-header-actions">{actions}</div>}
    </div>
  );
}

export function Empty({ title, sub, icon }: { title: string; sub?: string; icon: React.ReactNode }) {
  return (
    <div className="col" style={{ alignItems: 'center', padding: '60px 20px', color: 'var(--text-3)' }}>
      <div style={{ width: 44, height: 44, borderRadius: 12, background: 'var(--bg-2)',
                    display: 'grid', placeItems: 'center', marginBottom: 12, color: 'var(--text-3)' }}>
        {icon}
      </div>
      <div style={{ fontSize: 14, color: 'var(--text-1)', fontWeight: 500 }}>{title}</div>
      {sub && <div className="small muted" style={{ marginTop: 4 }}>{sub}</div>}
    </div>
  );
}

/**
 * A destructive action confirmed in place, not with a blocking `window.confirm`: the first click swaps the button for
 * the question plus "<confirmLabel>" / "Keep". Escape or Keep backs out and returns focus to the button.
 * Clicks don't bubble, so it is safe inside a clickable card or row.
 */
export function ConfirmButton({ children, prompt, confirmLabel = 'Delete', onConfirm, className = 'btn ghost sm', disabled, ariaLabel }: {
  children: React.ReactNode;
  /** The question shown while confirming, e.g. `Delete the schedule "Night"?` */
  prompt: string;
  confirmLabel?: string;
  onConfirm: () => void;
  className?: string;
  disabled?: boolean;
  ariaLabel?: string;
}) {
  const [asking, setAsking] = React.useState(false);
  const trigger = React.useRef<HTMLButtonElement>(null);
  const refocus = React.useRef(false);
  React.useEffect(() => {
    if (!asking && refocus.current) { refocus.current = false; trigger.current?.focus(); }
  }, [asking]);
  const keep = () => { refocus.current = true; setAsking(false); };
  if (asking) {
    return (
      <span className="confirm-inline" role="group" aria-label={prompt} onClick={e => e.stopPropagation()}
            onKeyDown={e => { if (e.key === 'Escape') { e.stopPropagation(); keep(); } }}>
        <span className="small confirm-prompt">{prompt}</span>
        <button className="btn sm text-err" onClick={() => { refocus.current = true; setAsking(false); onConfirm(); }}>{confirmLabel}</button>
        {/* focus lands on the safe choice: a stray double Enter keeps, never deletes */}
        <button className="btn ghost sm" autoFocus onClick={keep}>Keep</button>
      </span>
    );
  }
  return (
    <button ref={trigger} className={className} disabled={disabled} aria-label={ariaLabel}
            onClick={e => { e.stopPropagation(); setAsking(true); }}>
      {children}
    </button>
  );
}

/** A list that failed to load says so (with Retry) instead of looking empty. */
export function LoadError({ what, error, onRetry }: { what: string; error: string | null; onRetry: () => void }) {
  return (
    <div className="notice err row between gap-3 load-error" role="alert">
      <span className="small"><strong>Couldn't load {what}.</strong>{error ? ` ${error}` : ''}</span>
      <button className="btn sm shrink-0" onClick={onRetry}>{Icons.refresh} Retry</button>
    </div>
  );
}

/**
 * What an empty list shows: a loading line until the first answer, nothing extra on error (the `LoadError` banner
 * says it), and the screen's own empty state only once the server really said "none".
 */
export function ListState({ status, what, empty }: { status: LoadStatus; what: string; empty: React.ReactNode }) {
  if (status === 'loading') return <div className="muted small list-loading" role="status">Loading {what}…</div>;
  if (status === 'error') return null;
  return <>{empty}</>;
}

/** Topbar "Resync": refetches every list on screen (`requestResync`), spinning briefly so the click is visibly taken. */
export function ResyncButton() {
  const [busy, setBusy] = React.useState(false);
  React.useEffect(() => {
    if (!busy) return;
    const t = setTimeout(() => setBusy(false), 700);
    return () => clearTimeout(t);
  }, [busy]);
  return (
    <button className="btn sm" disabled={busy} aria-busy={busy}
            onClick={() => { setBusy(true); requestResync(); }}>
      <span className={`ico-wrap${busy ? ' spin-once' : ''}`}>{Icons.refresh}</span> Resync
    </button>
  );
}

export function Kv({ k, v }: { k: string; v: React.ReactNode }) {
  return (
    <div className="col">
      <div className="tag-key">{k.toUpperCase()}</div>
      <div style={{ marginTop: 4 }}>{v}</div>
    </div>
  );
}

// Re-export Icons for convenience
export { Icons };
