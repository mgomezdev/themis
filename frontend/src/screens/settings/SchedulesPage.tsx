// Settings → Availability schedules (BIZ-403): daily windows whose start/end switch assigned printers' queue on and off.
import { ConfirmButton, PrinterThumb } from '../../components/ui';
import { useCallback, useEffect, useState } from 'react';
import { createSchedule, deleteSchedule, getSchedules, updateSchedule, type Schedule } from '../../api/schedules';
import { fetchPrinters, type ApiPrinter } from '../../api/printers';
import { PageHeader } from '../../components/settingsUi';

interface Draft { name: string; start_time: string; end_time: string; printer_ids: number[] }

const BLANK: Draft = { name: 'Day shift', start_time: '08:00', end_time: '18:00', printer_ids: [] };

function Editor({ initial, printers, schedules, editingId, busy, onSave, onCancel }: {
  initial: Draft; printers: ApiPrinter[]; schedules: Schedule[]; editingId: number | null; busy: boolean;
  onSave: (d: Draft, applyNow: boolean) => void; onCancel: () => void;
}) {
  const [d, setD] = useState(initial);
  const [applyNow, setApplyNow] = useState(false);
  const valid = d.name.trim() !== '' && d.start_time !== '' && d.end_time !== '' && d.start_time !== d.end_time;
  const scheduleName = (id: number | null | undefined) => schedules.find(s => s.id === id)?.name;
  const toggle = (id: number) => setD(x => ({
    ...x, printer_ids: x.printer_ids.includes(id) ? x.printer_ids.filter(y => y !== id) : [...x.printer_ids, id].sort((a, b) => a - b),
  }));
  return (
    <div className="card col gap-3" style={{ padding: 16, marginBottom: 12 }}>
      <label className="col gap-1 small">Name
        <input className="input" value={d.name} onChange={e => setD({ ...d, name: e.target.value })} />
      </label>
      <div className="row gap-3">
        <label className="col gap-1 small">Queue on at
          <input className="input" type="time" value={d.start_time} onChange={e => setD({ ...d, start_time: e.target.value })} />
        </label>
        <label className="col gap-1 small">Queue off at
          <input className="input" type="time" value={d.end_time} onChange={e => setD({ ...d, end_time: e.target.value })} />
        </label>
      </div>
      {d.start_time !== '' && d.start_time === d.end_time && <div className="tiny" style={{ color: 'var(--err)' }}>Start and end must differ.</div>}
      <fieldset className="col gap-1 small" style={{ border: 0, padding: 0, margin: 0 }}>
        <legend className="small" style={{ marginBottom: 4 }}>Printers</legend>
        {printers.length === 0 && <span className="muted tiny">No printers yet.</span>}
        {printers.map(p => {
          const other = p.schedule_id != null && p.schedule_id !== editingId ? scheduleName(p.schedule_id) : undefined;
          return (
            <label key={p.id} className="row gap-2">
              <input type="checkbox" checked={d.printer_ids.includes(p.id)} onChange={() => toggle(p.id)} />
              <PrinterThumb printerId={p.id} size={24} />
              {p.name}
              {other && <span className="tiny muted">(now on “{other}”; moves here)</span>}
            </label>
          );
        })}
      </fieldset>
      <fieldset className="col gap-1 small" style={{ border: 0, padding: 0, margin: 0 }}>
        <legend className="small" style={{ marginBottom: 4 }}>When saved</legend>
        <label className="row gap-2">
          <input type="radio" name="apply" checked={!applyNow} onChange={() => setApplyNow(false)} />
          Leave each printer as it is; the next start or end acts
        </label>
        <label className="row gap-2">
          <input type="radio" name="apply" checked={applyNow} onChange={() => setApplyNow(true)} />
          Apply the window now (queue on inside it, off outside it)
        </label>
      </fieldset>
      <div className="tiny muted">
        Times use the Themis timezone (Settings → Print defaults). An end before the start runs past midnight. A schedule only switches
        queue pulls: a print already running finishes, and a print you start directly is never blocked. Switching a printer&apos;s queue
        off by hand pauses its schedule until you resume it on Fleet.
      </div>
      <div className="row gap-2">
        <button className="btn primary sm" disabled={busy || !valid}
                onClick={() => onSave({ ...d, name: d.name.trim() }, applyNow)}>Save</button>
        <button className="btn ghost sm" onClick={onCancel}>Cancel</button>
      </div>
    </div>
  );
}

export function SchedulesPage() {
  const [schedules, setSchedules] = useState<Schedule[] | null>(null);
  const [printers, setPrinters] = useState<ApiPrinter[]>([]);
  const [editing, setEditing] = useState<number | 'new' | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => Promise.all([getSchedules(), fetchPrinters()])
    .then(([s, p]) => { setSchedules(s); setPrinters(p); })
    .catch((e: unknown) => setError(e instanceof Error ? e.message : 'Could not load')), []);
  useEffect(() => { void load(); }, [load]);

  async function run(work: () => Promise<unknown>) {
    setBusy(true); setError(null);
    try { await work(); setEditing(null); await load(); }
    catch (e) { setError(e instanceof Error ? e.message : 'Save failed'); }
    finally { setBusy(false); }
  }

  const printerName = (id: number) => printers.find(p => p.id === id)?.name ?? `#${id}`;
  const list = schedules ?? [];

  return (
    <div>
      <PageHeader title="Availability schedules"
                  sub="When printers take queue work: each schedule switches its printers' queue on at the start and off at the end, once a day."
                  actions={<button className="btn sm" disabled={editing !== null} onClick={() => setEditing('new')}>Add schedule</button>} />
      {error && <div className="small" role="alert" style={{ color: 'var(--err)', marginBottom: 8 }}>{error}</div>}
      {editing === 'new' && (
        <Editor initial={BLANK} printers={printers} schedules={list} editingId={null} busy={busy} onCancel={() => setEditing(null)}
                onSave={(d, applyNow) => void run(() => createSchedule({ ...d, apply_now: applyNow }))} />
      )}
      {schedules?.length === 0 && editing !== 'new' && <div className="muted small">No schedules: printers take queue work whenever their queue is on.</div>}
      {list.map(s => editing === s.id ? (
        <Editor key={s.id} initial={{ name: s.name, start_time: s.start_time, end_time: s.end_time, printer_ids: [...s.printer_ids] }}
                printers={printers} schedules={list} editingId={s.id} busy={busy} onCancel={() => setEditing(null)}
                onSave={(d, applyNow) => void run(() => updateSchedule(s.id, { ...d, apply_now: applyNow }))} />
      ) : (
        <div key={s.id} className="row gap-3 small" style={{ padding: '10px 0', borderBottom: '1px solid var(--border-1)', alignItems: 'center' }}>
          <strong>{s.name}</strong>
          {s.available_now && <span className="pill ok">In window</span>}
          <span className="muted grow">
            {s.start_time}–{s.end_time} · {s.printer_ids.length ? s.printer_ids.map(printerName).join(', ') : 'no printers'}
          </span>
          <button className="btn ghost sm" disabled={editing !== null} onClick={() => setEditing(s.id)}>Edit</button>
          <ConfirmButton ariaLabel={`Delete ${s.name}`} disabled={busy}
                         prompt={`Delete the schedule "${s.name}"? Its printers keep their current queue state.`}
                         onConfirm={() => void run(() => deleteSchedule(s.id))}>Delete</ConfirmButton>
        </div>
      ))}
    </div>
  );
}
