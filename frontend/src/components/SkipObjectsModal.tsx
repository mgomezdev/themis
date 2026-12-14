import { useEffect, useState } from 'react';
import { getPrintObjects, skipObjects, type PrintObjects } from '../api/printers';
import type { PrinterId } from '../api/ids';
import { PlateMap } from './plateMap/PlateMap';
import type { Plate } from './plateMap/layout';
import { SKIP_STATES } from './skipStates';

/**
 * Skip objects on the active print (BIZ-396): the plate map with each object's live state. Clicking an object that is still
 * printing (on the map or in the list under it) selects it; nothing is sent until the person confirms. Objects that are skipped,
 * done or not reported can't be picked. No part is asked for here: that is plate closeout's job, where skipped objects start failed.
 */
export function SkipObjectsModal({ printerId, onClose }: { printerId: PrinterId; onClose: () => void }) {
  const [data, setData] = useState<PrintObjects | null>(null);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    getPrintObjects(printerId)
      .then(d => { if (alive) setData(d); })
      .catch(e => { if (alive) setError(e instanceof Error ? e.message : String(e)); });
    return () => { alive = false; };
  }, [printerId]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape' && !busy) onClose(); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [busy, onClose]);

  const printing = new Set((data?.objects ?? []).filter(o => o.state === 'printing').map(o => o.label));
  const toggle = (label: string) => {
    if (!printing.has(label)) return;
    setConfirming(false);
    setSelected(prev => {
      const next = new Set(prev);
      if (next.has(label)) next.delete(label); else next.add(label);
      return next;
    });
  };

  async function confirm() {
    setBusy(true);
    setError(null);
    try {
      setData(await skipObjects(printerId, [...selected]));
      setSelected(new Set());
      setConfirming(false);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setConfirming(false);
      // The plate moved on (an object finished, or was skipped elsewhere, or part of the send went through): show it as it is now,
      // and keep only the picks that can still be skipped.
      try {
        const fresh = await getPrintObjects(printerId);
        setData(fresh);
        const still = new Set(fresh.objects.filter(o => o.state === 'printing').map(o => o.label));
        setSelected(prev => new Set([...prev].filter(l => still.has(l))));
      } catch { /* keep what we had; the error above already says what went wrong */ }
    } finally {
      setBusy(false);
    }
  }

  const plate: Plate | null = data && data.objects.length > 0 ? {
    bed: data.bed,
    states: SKIP_STATES,
    objects: data.objects.map(o => ({
      label: o.label, footprint: o.footprint, selectable: o.state === 'printing',
      state: selected.has(o.label) ? 'selected' : o.state,
    })),
  } : null;
  const count = selected.size;

  return (
    <div role="dialog" aria-label="Skip objects" onClick={() => { if (!busy) onClose(); }}
         style={{ position: 'fixed', inset: 0, background: 'var(--scrim)', display: 'grid', placeItems: 'center', zIndex: 50 }}>
      <div className="card" style={{ padding: 20, minWidth: 360, maxWidth: 760, maxHeight: '92vh', overflow: 'auto' }}
           onClick={e => e.stopPropagation()}>
        <div style={{ fontSize: 15, fontWeight: 600, marginBottom: 4 }}>Skip objects</div>
        <div className="tiny muted" style={{ marginBottom: 12 }}>
          Pick the objects to stop printing. The rest of the plate keeps printing. Which part each was is asked at plate closeout.
        </div>
        {data == null && !error && <div className="small muted">Loading…</div>}
        {data != null && !plate && <div className="small muted">No objects to skip: this print has no object map.</div>}
        {plate && <PlateMap plate={plate} onObjectClick={toggle} />}
        {error && <div className="small text-err" role="alert" style={{ marginTop: 8 }}>{error}</div>}
        <div className="row gap-2" style={{ marginTop: 14, justifyContent: 'flex-end', flexWrap: 'wrap' }}>
          <button className="btn ghost" onClick={onClose}>Close</button>
          {!confirming ? (
            <button className="btn" disabled={count === 0} onClick={() => setConfirming(true)}>
              Skip {count || ''} object{count === 1 ? '' : 's'}…
            </button>
          ) : (
            <>
              <span className="small" style={{ alignSelf: 'center' }}>
                Stop printing {count} object{count === 1 ? '' : 's'}? This can't be undone.
              </span>
              <button className="btn ghost" onClick={() => setConfirming(false)} disabled={busy}>Back</button>
              <button className="btn primary" onClick={() => void confirm()} disabled={busy}>
                {busy ? 'Skipping…' : 'Confirm skip'}
              </button>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
