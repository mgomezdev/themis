import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { fmtBytes, fmtDuration } from '../data/helpers';
import { Icons } from '../components/icons';
import {
  deleteRecording, listAllRecordings, recordingDownloadUrl, recordingThumbnailUrl, recordingVideoUrl,
  type PrinterRecording, type PrinterRecordings,
} from '../api/recordings';
import {
  SPEEDS, dayLabel, flatten, groupItems, type Grouping, type RecordingItem,
} from './recordingsModel';
import type { PrinterId } from '../api/ids';

type View = 'grid' | 'list';
const VIEW_KEY = 'themis.recordings.view';
const GROUP_KEY = 'themis.recordings.group';
const ADVANCE_KEY = 'themis.recordings.autoAdvance';
const GROUPINGS: { value: Grouping; label: string }[] = [
  { value: 'none', label: 'Newest first' }, { value: 'day', label: 'By day' }, { value: 'printer', label: 'By printer' },
];
function timeOf(iso: string | null): string {
  if (!iso) return '';
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? '' : d.toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' });
}

const title = (r: PrinterRecording) => (r.print_name ?? r.name).replace(/\.(gcode\.3mf|gcode|bgcode|3mf|mp4|mkv|webm|mov|avi)$/i, '');

function loadView(): View {
  try { return localStorage.getItem(VIEW_KEY) === 'list' ? 'list' : 'grid'; } catch { return 'grid'; }
}

function loadGrouping(): Grouping {
  try {
    const g = localStorage.getItem(GROUP_KEY);
    return g === 'day' || g === 'printer' ? g : 'none';
  } catch { return 'none'; }
}

function remember(key: string, value: string) {
  try { localStorage.setItem(key, value); } catch { /* private mode: keep it in memory */ }
}

function StatusBadge({ status }: { status: PrinterRecording['status'] }) {
  if (status === 'ready') return null;
  return status === 'processing'
    ? <span className="pill info" data-testid="rec-processing"><span className="dot" />Generating…</span>
    : <span className="pill err" data-testid="rec-failed"><span className="dot" />Failed</span>;
}

function Thumb({ item }: { item: RecordingItem }) {
  const [failed, setFailed] = useState(false);
  const { rec } = item;
  return (
    <div className="rec-thumb">
      {rec.has_thumbnail && !failed
        ? <img src={recordingThumbnailUrl(item.printerId, rec.id)} alt="" loading="lazy" onError={() => setFailed(true)} />
        : <div className="rec-thumb-empty">{rec.status === 'ready' && Icons.film}</div>}
      <span className="rec-chip rec-chip-printer">{item.printerName}</span>
      {rec.print_seconds != null && <span className="rec-chip rec-chip-time" title="How long the print ran">{Icons.clock} {fmtDuration(rec.print_seconds)}</span>}
      {rec.status === 'ready'
        ? <span className="rec-play" aria-hidden>{Icons.play}</span>
        : <span className="rec-status"><StatusBadge status={rec.status} /></span>}
    </div>
  );
}

function Actions({ item, onDelete, busy, compact = false }: {
  item: RecordingItem; onDelete: (i: RecordingItem) => void; busy: boolean; compact?: boolean;
}) {
  const ready = item.rec.status === 'ready';
  return (
    <span className="row gap-1">
      {ready && (
        <a className={`btn sm${compact ? ' icon' : ''}`} href={recordingDownloadUrl(item.printerId, item.rec.id)} download={item.rec.name}
           aria-label={`Download ${item.rec.name}`} title="Download" onClick={e => e.stopPropagation()}>
          {Icons.download}{!compact && ' Download'}</a>
      )}
      {item.canDelete && (
        <button className="btn ghost sm icon" disabled={busy} aria-label={`Delete ${item.rec.name}`} title="Delete from the printer"
                onClick={e => { e.stopPropagation(); onDelete(item); }}>{Icons.trash}</button>
      )}
    </span>
  );
}

function meta(item: RecordingItem, withDay: boolean): string {
  const when = [withDay && item.rec.created_at ? dayLabel(item.rec.created_at) : null, timeOf(item.rec.created_at)].filter(Boolean).join(' ');
  return [when, item.rec.size != null ? fmtBytes(item.rec.size) : null].filter(Boolean).join(' · ');
}

export function RecordingPlayer({ items, index, onIndex, onClose }: {
  items: RecordingItem[]; index: number; onIndex: (i: number) => void; onClose: () => void;
}) {
  const item = items[index]!;
  const video = useRef<HTMLVideoElement>(null);
  const [speed, setSpeed] = useState<number>(1);
  const [error, setError] = useState(false);
  const [advance, setAdvance] = useState(() => { try { return localStorage.getItem(ADVANCE_KEY) !== 'off'; } catch { return true; } });
  const toggleAdvance = () => setAdvance(a => { remember(ADVANCE_KEY, a ? 'off' : 'on'); return !a; });
  const playable = items.map((it, i) => ({ it, i })).filter(x => x.it.rec.status === 'ready');
  const pos = playable.findIndex(x => x.i === index);
  const prev = pos > 0 ? playable[pos - 1]!.i : null;
  const next = pos >= 0 && pos < playable.length - 1 ? playable[pos + 1]!.i : null;

  const body = useRef<HTMLDivElement>(null);
  useEffect(() => {                                   // focus moves into the dialog and back to where it was on close
    const before = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    body.current?.querySelector<HTMLElement>('button')?.focus();
    return () => { before?.focus(); };
  }, []);
  const trapTab = (e: React.KeyboardEvent) => {
    if (e.key !== 'Tab' || !body.current) return;
    const f = [...body.current.querySelectorAll<HTMLElement>('button:not([disabled]), a[href], video, [tabindex]:not([tabindex="-1"])')];
    if (!f.length) return;
    const first = f[0]!, last = f[f.length - 1]!;
    if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
  };

  useEffect(() => { setError(false); }, [index]);
  useEffect(() => { if (video.current) video.current.playbackRate = speed; }, [speed, index]);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
      else if (e.target instanceof HTMLVideoElement) return;          // the player's own keys seek
      else if (e.key === 'ArrowLeft' && prev != null) onIndex(prev);
      else if (e.key === 'ArrowRight' && next != null) onIndex(next);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [prev, next, onIndex, onClose]);

  return (
    <div className="rec-modal" role="dialog" aria-modal="true" aria-label={`Recording ${item.rec.name}`} onClick={onClose}>
      <div className="card rec-modal-body" ref={body} onKeyDown={trapTab} onClick={e => e.stopPropagation()}>
        <div className="row gap-3 between" style={{ marginBottom: 10 }}>
          <div className="min-0">
            <div className="fw-600 rec-title" title={item.rec.name}>{title(item.rec)}</div>
            <div className="tiny muted">
              {item.printerName} · {dayLabel(item.rec.created_at)} {timeOf(item.rec.created_at)}
              {item.rec.print_seconds != null && <> · printed in {fmtDuration(item.rec.print_seconds)}</>}
              {item.rec.size != null && <> · {fmtBytes(item.rec.size)}</>}
            </div>
          </div>
          <button className="btn ghost sm icon" aria-label="Close" onClick={onClose}>{Icons.x}</button>
        </div>
        <div className="rec-stage">
          {error ? (
            <div className="rec-stage-error" role="alert">
              <div>Your browser can't play this file.</div>
              <a className="btn sm primary" href={recordingDownloadUrl(item.printerId, item.rec.id)} download={item.rec.name}>
                {Icons.download} Download it instead</a>
            </div>
          ) : (
            <video key={item.key} ref={video} src={recordingVideoUrl(item.printerId, item.rec.id)} controls autoPlay muted
                   loop={!advance || next == null} playsInline preload="metadata" data-testid="rec-video" onError={() => setError(true)}
                   onLoadedMetadata={e => { e.currentTarget.playbackRate = speed; }}
                   onEnded={() => { if (advance && next != null) onIndex(next); }} />
          )}
        </div>
        <div className="row gap-2 wrap" style={{ marginTop: 10 }}>
          <button className="btn sm" disabled={prev == null} onClick={() => prev != null && onIndex(prev)} aria-label="Newer recording">
            {Icons.chevL}</button>
          <button className="btn sm" disabled={next == null} onClick={() => next != null && onIndex(next)} aria-label="Older recording">
            {Icons.chevR}</button>
          <span className="tiny muted">{pos + 1} / {playable.length}</span>
          <button className={`btn sm${advance ? ' primary' : ''}`} aria-pressed={advance} onClick={toggleAdvance}
                  title="When a recording ends, play the next older one">Auto-advance</button>
          <span className="grow" />
          <span className="row gap-1" role="group" aria-label="Playback speed">
            {SPEEDS.map(s => (
              <button key={s} className={`btn sm${speed === s ? ' primary' : ''}`} aria-pressed={speed === s}
                      onClick={() => setSpeed(s)}>{s}×</button>
            ))}
          </span>
          <a className="btn sm primary" href={recordingDownloadUrl(item.printerId, item.rec.id)} download={item.rec.name}>
            {Icons.download} Download</a>
        </div>
      </div>
    </div>
  );
}

export function RecordingsScreen() {
  const [printers, setPrinters] = useState<PrinterRecordings[]>([]);
  const [loading, setLoading] = useState(true);
  const [filter, setFilter] = useState('');
  const [printerFilter, setPrinterFilter] = useState<PrinterId | 'all'>('all');
  const [view, setViewState] = useState<View>(loadView);
  const [grouping, setGroupingState] = useState<Grouping>(loadGrouping);
  const [playing, setPlaying] = useState<string | null>(null);   // a key, not a position: the list can change underneath
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<{ kind: 'ok' | 'err'; text: string } | null>(null);

  const setView = (v: View) => { setViewState(v); remember(VIEW_KEY, v); };
  const setGrouping = (g: Grouping) => { setGroupingState(g); remember(GROUP_KEY, g); };

  const load = useCallback(async () => {
    setLoading(true);
    try {
      setPrinters(await listAllRecordings());
    } catch (e) {
      setNotice({ kind: 'err', text: `Could not load recordings: ${e instanceof Error ? e.message : String(e)}` });
    } finally {
      setLoading(false);
    }
  }, []);
  useEffect(() => { void load(); }, [load]);

  const all = useMemo(() => flatten(printers), [printers]);
  const needle = filter.trim().toLowerCase();
  const shown = useMemo(() => all.filter(i =>
    (printerFilter === 'all' || i.printerId === printerFilter)
    && (!needle || `${i.rec.name} ${i.rec.print_name ?? ''} ${i.printerName}`.toLowerCase().includes(needle))), [all, printerFilter, needle]);
  const groups = useMemo(() => groupItems(shown, grouping), [shown, grouping]);
  const notes = printers.filter(p => p.error || p.unavailable);
  useEffect(() => {                                    // a refresh dropped the filtered printer: show everything again
    if (printerFilter !== 'all' && !loading && !printers.some(p => p.printer_id === printerFilter)) setPrinterFilter('all');
  }, [printers, printerFilter, loading]);
  const playingIndex = playing == null ? -1 : shown.findIndex(i => i.key === playing);

  async function remove(item: RecordingItem) {
    if (!window.confirm(`Delete ${item.rec.name} from ${item.printerName}? This cannot be undone.`)) return;
    setBusy(true);
    setNotice(null);
    try {
      await deleteRecording(item.printerId, item.rec.id);
      setPrinters(prev => prev.map(p => p.printer_id !== item.printerId ? p
        : { ...p, recordings: p.recordings.filter(r => r.id !== item.rec.id) }));
      setNotice({ kind: 'ok', text: `Deleted ${item.rec.name} from ${item.printerName}` });
    } catch (e) {
      setNotice({ kind: 'err', text: `Delete failed on ${item.printerName}: ${e instanceof Error ? e.message : String(e)}` });
    } finally {
      setBusy(false);
    }
  }

  const open = (index: number) => { const it = shown[index]; if (it?.rec.status === 'ready') setPlaying(it.key); };

  return (
    <div data-testid="recordings">
      <div className="row gap-3 wrap" style={{ marginBottom: 14 }}>
        <input className="input" placeholder="Filter by print or file name…" aria-label="Filter recordings" style={{ maxWidth: 280 }}
               value={filter} onChange={e => setFilter(e.target.value)} />
        <span className="row gap-1" role="group" aria-label="View">
          <button className={`btn sm icon${view === 'grid' ? ' primary' : ''}`} aria-pressed={view === 'grid'} aria-label="Grid view"
                  onClick={() => setView('grid')}>{Icons.grid}</button>
          <button className={`btn sm icon${view === 'list' ? ' primary' : ''}`} aria-pressed={view === 'list'} aria-label="List view"
                  onClick={() => setView('list')}>{Icons.list}</button>
        </span>
        <select className="input" style={{ width: 'auto' }} aria-label="Group recordings" value={grouping}
                onChange={e => setGrouping(e.target.value as Grouping)}>
          {GROUPINGS.map(g => <option key={g.value} value={g.value}>{g.label}</option>)}
        </select>
        <button className="btn sm" onClick={() => void load()} disabled={loading}>{Icons.refresh} Refresh</button>
        <span className="small muted">Timelapses stored on the printers, streamed straight from them.</span>
      </div>

      {printers.length > 1 && (
        <div className="row gap-2 wrap" style={{ marginBottom: 14 }} role="group" aria-label="Printer">
          <button className={`btn sm${printerFilter === 'all' ? ' primary' : ''}`} aria-pressed={printerFilter === 'all'}
                  onClick={() => setPrinterFilter('all')}>All · {all.length}</button>
          {printers.map(p => (
            <button key={p.printer_id} className={`btn sm${printerFilter === p.printer_id ? ' primary' : ''}`}
                    aria-pressed={printerFilter === p.printer_id} onClick={() => setPrinterFilter(p.printer_id)}>
              {p.printer_name} · {p.recordings.length}</button>
          ))}
        </div>
      )}

      {notice && (
        <div role={notice.kind === 'err' ? 'alert' : 'status'} className={`notice ${notice.kind === 'err' ? 'err' : 'ok'}`}
             style={{ marginBottom: 12 }}>{notice.text}</div>
      )}
      {notes.length > 0 && (
        <div className="col gap-1" style={{ marginBottom: 14 }} data-testid="rec-notes">
          {notes.map(p => (
            <div key={p.printer_id} className={`small ${p.error ? 'text-warn' : 'muted'}`}>
              <span className="fw-600">{p.printer_name}:</span> {p.error ?? p.unavailable}</div>
          ))}
        </div>
      )}

      {loading && <div className="rec-grid">{[0, 1, 2, 3].map(i => <div key={i} className="rec-card rec-skeleton" />)}</div>}
      {!loading && printers.length === 0 && (
        <div className="rec-empty" data-testid="recordings-empty">
          {Icons.film}
          <div className="fw-600">No printer can serve recordings right now</div>
          <div className="small muted">Printers appear here once they are connected and their plugin supports recordings.</div>
        </div>
      )}
      {!loading && printers.length > 0 && shown.length === 0 && (
        <div className="rec-empty" data-testid="recordings-none">
          {Icons.film}
          <div className="fw-600">{all.length === 0 ? 'No recordings yet' : 'Nothing matches the filter'}</div>
          {all.length === 0 && <div className="small muted">Turn on timelapse for a printer and its next print shows up here.</div>}
        </div>
      )}

      {!loading && groups.map(g => (
        <section key={g.label || 'all'} style={{ marginBottom: 20 }}>
          {g.label && <h3 className="rec-day">{g.label}</h3>}
          {view === 'grid' ? (
            <div className="rec-grid">
              {g.items.map(({ item, index }) => (
                <div key={item.key} className={`rec-card${item.rec.status === 'ready' ? '' : ' unready'}`} data-testid="rec-card">
                  <button className="rec-open" onClick={() => open(index)} disabled={item.rec.status !== 'ready'}
                          aria-label={item.rec.status === 'ready' ? `Play ${item.rec.name}` : `${item.rec.name} (${item.rec.status})`}>
                    <Thumb item={item} />
                  </button>
                  <div className="rec-card-foot">
                    <div className="min-0 grow">
                      <div className="rec-title fw-500" title={item.rec.name}>{title(item.rec)}</div>
                      <div className="tiny muted">{meta(item, grouping !== 'day')}</div>
                    </div>
                    <Actions item={item} onDelete={i => void remove(i)} busy={busy} compact />
                  </div>
                </div>
              ))}
            </div>
          ) : (
            <table className="tbl w-full">
              <thead><tr><th>Recording</th><th>Printer</th><th>Time</th><th>Print</th><th>Size</th><th /></tr></thead>
              <tbody>
                {g.items.map(({ item, index }) => (
                  <tr key={item.key} data-testid="rec-row">
                    <td>
                      {item.rec.status === 'ready'
                        ? <button className="btn ghost sm" onClick={() => open(index)} aria-label={`Play ${item.rec.name}`}>{Icons.play} {title(item.rec)}</button>
                        : <span className="row gap-2">{title(item.rec)} <StatusBadge status={item.rec.status} /></span>}
                    </td>
                    <td className="small">{item.printerName}</td>
                    <td className="small muted">{grouping === 'day' ? timeOf(item.rec.created_at) : `${dayLabel(item.rec.created_at)} ${timeOf(item.rec.created_at)}`}</td>
                    <td className="small num">{item.rec.print_seconds != null ? fmtDuration(item.rec.print_seconds) : '—'}</td>
                    <td className="small num">{item.rec.size != null ? fmtBytes(item.rec.size) : '—'}</td>
                    <td className="text-right"><Actions item={item} onDelete={i => void remove(i)} busy={busy} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </section>
      ))}

      {playingIndex >= 0 && (
        <RecordingPlayer items={shown} index={playingIndex} onIndex={i => setPlaying(shown[i]?.key ?? null)}
                         onClose={() => setPlaying(null)} />
      )}
    </div>
  );
}
