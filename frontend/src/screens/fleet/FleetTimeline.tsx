// BIZ-397: one lane per printer with its current job and the queued jobs where they are expected to run; drag a queued job
// to another lane to plan it for that printer (the server refuses an ineligible printer and says why).
import { useCallback, useEffect, useRef, useState } from 'react';
import { openLiveSocket } from '../../api/client';
import { PrinterThumb } from '../../components/ui';
import { getForecast, setPlannedPrinter, type Forecast, type ForecastItem } from '../../api/forecast';
import { parseWsMessage } from '../../api/wsMessages';
import type { Printer } from '../../data/types';
import { gridLines, HOUR_PX, span, ticks } from './forecastLayout';

const REFRESH_MS = 60_000;
const LANE_H = 44;
const NAME_W = 180;
const HEADER_H = 20;                        // the hour labels; half-hour lines start below it so they don't cross the text

function clock(iso: string): string {
  return new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
}

function itemTitle(i: ForecastItem): string {
  const fixed = i.job_id === null ? `${i.status}, not a Themis job: can't be moved` : `${i.status}: can't be moved`;
  return `${i.name}\n${clock(i.start)}–${clock(i.end)}${i.estimated ? ' (no estimate: 1 h placeholder)' : ''}`
    + (i.draggable ? '\nDrag to another printer to plan it there' : `\n${fixed}`);
}

/** `printers`: the live fleet. A lane has no printer state, and its job stays "printing" while the printer is paused. */
export function FleetTimeline({ printers }: { printers: Printer[] }) {
  const [data, setData] = useState<Forecast | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [dragJob, setDragJob] = useState<number | null>(null);
  const pending = useRef<ReturnType<typeof setTimeout> | null>(null);

  const load = useCallback(() => {
    getForecast().then(f => { setData(f); setError(null); }).catch(e => setError(e instanceof Error ? e.message : String(e)));
  }, []);

  useEffect(() => {
    load();
    const timer = setInterval(load, REFRESH_MS);
    const soon = () => {                       // coalesce a burst of updates into one refetch
      if (pending.current) return;
      pending.current = setTimeout(() => { pending.current = null; load(); }, 500);
    };
    const close = openLiveSocket((e) => {
      const msg = parseWsMessage(e);
      if (msg && (msg.type === 'queue_update' || msg.type === 'job_update')) soon();
    }, load);
    return () => {
      clearInterval(timer);
      if (pending.current) clearTimeout(pending.current);
      close();
    };
  }, [load]);

  async function plan(jobId: number, printerId: number | null) {
    try {
      await setPlannedPrinter(jobId, printerId);
      setNotice(null);
      load();
    } catch (e) {
      const msg = e instanceof Error ? e.message : String(e);
      setNotice(printerId === null ? `Can't clear the plan: ${msg}` : `Can't move it there: ${msg}`);
    }
  }

  async function drop(printerId: number) {
    const jobId = dragJob;
    setDragJob(null);
    if (jobId !== null) await plan(jobId, printerId);
  }

  if (error && !data) return <div className="muted small" role="alert">Couldn't load the forecast: {error}</div>;
  if (!data) return <div className="muted small">Loading forecast…</div>;

  const origin = Date.parse(data.generated_at);
  const hours = Math.round((Date.parse(data.horizon_end) - origin) / 3600_000);
  const width = hours * HOUR_PX;

  return (
    <div className="card" style={{ padding: 12 }}>
      <div className="row" style={{ justifyContent: 'space-between', marginBottom: 8 }}>
        <div className="muted small">Forecast for the next {hours} h — an estimate from the queue order, print-time estimates and printer availability. Drag a queued job to plan it on another printer; click its 📌 to clear the plan.</div>
      </div>
      {notice && <div className="pill warn" role="alert" style={{ marginBottom: 8 }}>{notice}</div>}
      <div style={{ display: 'flex' }}>
        <div style={{ width: NAME_W, flex: 'none', paddingTop: HEADER_H }}>
          {data.lanes.map(l => (
            <div key={l.printer_id} style={{ height: LANE_H, display: 'flex', alignItems: 'center', fontSize: 13, gap: 6 }}>
              <PrinterThumb printerId={l.printer_id} printing={printers.some(p => p.id === String(l.printer_id) && p.status === 'printing')} size={36} />
              <span className="nowrap" style={{ overflow: 'hidden', textOverflow: 'ellipsis' }}>{l.name}</span>
              {!l.online && <span className="muted small">offline</span>}
            </div>
          ))}
        </div>
        <div style={{ overflowX: 'auto', flex: 1 }}>
          <div style={{ width, position: 'relative' }}>
            {/* first child, so the lanes and their jobs paint over the lines */}
            <svg className="timeline-marks" aria-hidden="true">
              {gridLines(origin, hours).map(([x, hour]) => (
                <line key={x} className={hour ? 'hour' : 'half'} x1={x + 0.5} x2={x + 0.5} y1={hour ? 0 : HEADER_H} y2="100%" />
              ))}
            </svg>
            <div style={{ height: HEADER_H, position: 'relative', borderBottom: '1px solid var(--border-1)' }}>
              {ticks(origin, hours).map(([x, label]) => (
                <span key={x} className="muted" style={{ position: 'absolute', left: x, paddingLeft: 4, fontSize: 10, whiteSpace: 'nowrap' }}>{label}</span>
              ))}
            </div>
            {data.lanes.map(l => (
              <div key={l.printer_id} data-testid={`lane-${l.printer_id}`}
                   onDragOver={e => { if (dragJob !== null) e.preventDefault(); }}
                   onDrop={e => { e.preventDefault(); void drop(l.printer_id); }}
                   style={{ height: LANE_H, position: 'relative', borderBottom: '1px solid var(--border-1)' }}>
                {l.unavailable.map((u, n) => {
                  const s = span(origin, hours, u.start, u.end);
                  return s && (
                    <div key={n} title={u.reason} aria-label={`Unavailable: ${u.reason}`}
                         style={{ position: 'absolute', left: s[0], width: s[1], top: 0, bottom: 0,
                                  background: 'repeating-linear-gradient(45deg, var(--bg-1), var(--bg-1) 4px, transparent 4px, transparent 8px)', opacity: 0.8 }} />
                  );
                })}
                {l.items.map(i => {
                  const s = span(origin, hours, i.start, i.end);
                  const jobId = i.job_id;                // null: a print with no Themis job (at most one per lane)
                  return s && (
                    <div key={jobId ?? 'outside'} data-testid={jobId === null ? `outside-${l.printer_id}` : `item-${jobId}`} title={itemTitle(i)}
                         draggable={i.draggable}
                         onDragStart={e => { if (!i.draggable || jobId === null) { e.preventDefault(); return; } e.dataTransfer.setData('text/plain', String(jobId)); setDragJob(jobId); }}
                         onDragEnd={() => setDragJob(null)}
                         style={{ position: 'absolute', left: s[0], width: s[1], top: 6, bottom: 6, borderRadius: 4, overflow: 'hidden',
                                  padding: '2px 6px', fontSize: 11, whiteSpace: 'nowrap', textOverflow: 'ellipsis',
                                  cursor: i.draggable ? 'grab' : 'default',
                                  // the tint is translucent: the solid layer under it keeps the time lines from showing through
                                  background: i.draggable ? 'linear-gradient(var(--accent-tint), var(--accent-tint)), var(--bg-1)' : 'var(--accent-lo)',
                                  border: `1px ${i.estimated ? 'dashed' : 'solid'} var(--border-2)` }}>
                      {i.planned && (i.draggable && jobId !== null
                        ? <button type="button" draggable={false} aria-label={`Clear the plan for ${i.name}`}
                                  title="Planned here — click to let the queue choose the printer again"
                                  onClick={e => { e.stopPropagation(); void plan(jobId, null); }}
                                  style={{ border: 'none', background: 'none', padding: 0, marginRight: 4, cursor: 'pointer', fontSize: 11 }}>📌</button>
                        : '📌 ')}{i.name}{i.estimated && ' ~'}
                    </div>
                  );
                })}
              </div>
            ))}
          </div>
        </div>
      </div>
      {data.unplaced.length > 0 && (
        <div className="muted small" style={{ marginTop: 8 }}>
          Not on the timeline: {data.unplaced.map(u => `${u.name} (${u.reason})`).join(', ')}
        </div>
      )}
    </div>
  );
}
