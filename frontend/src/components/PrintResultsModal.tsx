import { useMemo, useState } from 'react';
import { markPlateCleared, type Closeout, type ObjectMark, type PlateResults } from '../api/printers';
import { PlateMap } from './plateMap/PlateMap';
import type { Plate } from './plateMap/layout';
import { CLOSEOUT_STATES, closeoutProblem, type Mark, type Marked } from './closeout';
import { asProjectItemId, type ProjectItemId } from '../api/ids';

/**
 * Plate closeout (BIZ-404, replacing BIZ-364's per-part counts): the plate as the slicer laid it out. Every object starts
 * succeeded (one skipped during the print starts failed); the person marks only what didn't succeed — red failed, yellow did
 * not print — and on a project job picks which part each one was. Failed and not-printed parts go back into the queue on their
 * own; only failures count toward the retry limit. A plate with no objects at all gets the two whole-plate buttons alone.
 */
export function PrintResultsModal({ printerId, pending, onClose, onDone, onSubmit }: {
  printerId?: string;
  pending: PlateResults;
  onClose: () => void;
  onDone: () => void;
  /** Late-report mode (History): save the closeout here instead of clearing the printer's plate. */
  onSubmit?: (closeout: Closeout) => Promise<void>;
}) {
  const initial = useMemo(() => Object.fromEntries(pending.objects.filter(o => o.state !== 'ok')
    .map(o => [o.label, { state: o.state as Mark, part: null }])) as Record<string, Marked>, [pending]);
  // A failed print opens on "whole plate failed": the person marks what is usable instead.
  const [wholeFailed, setWholeFailed] = useState(pending.print_failed);
  const [marks, setMarks] = useState<Record<string, Marked>>(initial);
  const [selected, setSelected] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const isTest = pending.test_print_waiver_id != null;        // BIZ-365: a test print of a waived part
  const [clearIt, setClearIt] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const hasObjects = pending.objects.length > 0;

  const plate: Plate = {
    bed: pending.bed,
    states: CLOSEOUT_STATES,
    objects: pending.objects.map(o => ({
      label: o.label, selectable: true, footprint: o.footprint,
      state: wholeFailed ? 'failed' : (marks[o.label]?.state ?? 'ok'),
    })),
  };
  const problem = wholeFailed ? null : closeoutProblem(pending, marks);
  const anyFailed = wholeFailed || Object.values(marks).some(m => m.state === 'failed');

  // A plate of one part needs no pick: every object is that part.
  const onlyPart = pending.project_job && pending.parts.length === 1 ? pending.parts[0]!.project_item_id : null;
  const whole = (failed: boolean) => { setWholeFailed(failed); setMarks({}); setSelected(null); };
  /** Set one object. An edit after "whole plate failed" leaves whole-plate mode with every other object still failed,
   *  so marking the usable ones succeeded credits only those. */
  const setObject = (label: string, state: Mark | 'ok', part?: ProjectItemId | null) => {
    const base: Record<string, Marked> = wholeFailed
      ? Object.fromEntries(pending.objects.map(o => [o.label, { state: 'failed', part: onlyPart }]))
      : marks;
    setWholeFailed(false);
    const next = { ...base };
    if (state === 'ok') delete next[label];
    else next[label] = { state, part: part !== undefined ? part : (base[label]?.part ?? onlyPart) };
    setMarks(next);
  };

  async function submit() {
    if (pending.job_id == null || problem) return;
    setSaving(true);
    setError(null);
    try {
      const objects: ObjectMark[] = wholeFailed ? [] : Object.entries(marks).map(([label, m]) => ({
        label, state: m.state, ...(pending.project_job ? { project_item_id: m.part } : {}),
      }));
      const closeout: Closeout = { objects, whole_plate_failed: wholeFailed };
      if (onSubmit) await onSubmit(closeout);
      else await markPlateCleared(printerId as string, {
        job_id: pending.job_id, ...closeout, report_later: true, ...(isTest ? { clear_waiver: clearIt && !anyFailed } : {}),
      });
      onDone();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setSaving(false);
    }
  }

  const current = selected == null ? null : (wholeFailed ? { state: 'failed' as const, part: onlyPart } : marks[selected] ?? null);
  const obj = pending.objects.find(o => o.label === selected);

  return (
    <div role="dialog" aria-label="Print results" onClick={e => e.stopPropagation()}   // a stray click keeps the marks
         style={{ position: 'fixed', inset: 0, background: 'var(--scrim)', display: 'grid', placeItems: 'center', zIndex: 50 }}>
      <div className="card" style={{ padding: 20, minWidth: 360, maxWidth: 760, maxHeight: '92vh', overflow: 'auto' }}
           onClick={e => e.stopPropagation()}>
        <div style={{ fontSize: 15, fontWeight: 600, marginBottom: 4 }}>Print results</div>
        <div className="tiny muted" style={{ marginBottom: 12 }}>
          {hasObjects
            ? 'Everything succeeded unless you mark it. Click an object that failed or did not print.'
            : 'Did this plate print?'}
          {pending.project_job && ' Failed and not-printed parts go back into the queue on their own.'}
        </div>
        <div className="row gap-2" style={{ marginBottom: 10 }}>
          <button className="btn sm" aria-pressed={!wholeFailed && Object.keys(marks).length === 0} onClick={() => whole(false)}>
            Whole plate succeeded
          </button>
          <button className="btn sm" aria-pressed={wholeFailed} onClick={() => whole(true)}>Whole plate failed</button>
        </div>
        {hasObjects && <PlateMap plate={plate} onObjectClick={setSelected} />}
        {obj && (
          <div className="card" role="group" aria-label={`Result for ${obj.label}`} style={{ padding: 12, marginTop: 10 }}>
            <div className="small" style={{ fontWeight: 600, marginBottom: 8, overflowWrap: 'anywhere' }}>
              {obj.label}{obj.skipped && <span className="muted"> (skipped during the print)</span>}
            </div>
            <div className="row gap-2" style={{ flexWrap: 'wrap', alignItems: 'center' }}>
              {CLOSEOUT_STATES.map(s => (
                <button key={s.id} className="btn sm" aria-pressed={(current?.state ?? 'ok') === s.id}
                        onClick={() => setObject(obj.label, s.id as Mark | 'ok')}>{s.name}</button>
              ))}
              {pending.project_job && current && (
                <select className="input" aria-label={`Part for ${obj.label}`} value={current.part ?? ''} style={{ minWidth: 160 }}
                        onChange={e => setObject(obj.label, current.state, e.target.value === '' ? null : asProjectItemId(Number(e.target.value)))}>
                  <option value="">Which part was it?</option>
                  {pending.parts.map(p => (
                    <option key={p.project_item_id} value={p.project_item_id}>{p.file_name} × {p.quantity}</option>
                  ))}
                </select>
              )}
            </div>
          </div>
        )}
        {isTest && (
          <label className="row gap-2 small" style={{ alignItems: 'center', marginTop: 12 }}>
            <input type="checkbox" checked={clearIt} onChange={e => setClearIt(e.target.checked)} />
            This was a test print: clear the waiver if nothing failed
          </label>
        )}
        {pending.print_failed && (
          <div className="notice warn small" role="note" style={{ marginTop: 12 }}>
            This print ended in a failure{hasObjects ? ' — mark the objects that are usable as succeeded.' : '.'}
          </div>
        )}
        {problem && <div className="small muted" role="status" style={{ marginTop: 10 }}>{problem}</div>}
        {error && <div style={{ color: 'var(--err)', fontSize: 13, marginTop: 10 }}>{error}</div>}
        <div className="row gap-2" style={{ justifyContent: 'flex-end', marginTop: 14 }}>
          <button className="btn ghost sm" onClick={onClose}>Cancel</button>
          <button className="btn primary sm" disabled={saving || problem != null} onClick={() => void submit()}>
            {saving ? 'Saving…' : onSubmit ? 'Save results' : 'Clear plate'}
          </button>
        </div>
      </div>
    </div>
  );
}
