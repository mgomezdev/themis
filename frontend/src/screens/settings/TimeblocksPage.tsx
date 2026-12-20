// Settings → Priority timeblocks (BIZ-402): recurring windows in which the queue starts long jobs first.
import { ConfirmButton } from '../../components/ui';
import { useCallback, useEffect, useState } from 'react';
import { createTimeblock, deleteTimeblock, getTimeblocks, updateTimeblock, type Timeblock, type TimeblockInput } from '../../api/timeblocks';
import { PageHeader } from '../../components/settingsUi';
import { DAYS, formatDays, formatThreshold } from '../../api/timeblockFormat';

const BLANK: TimeblockInput = { name: 'Overnight', days: [0, 1, 2, 3, 4, 5, 6], start_time: '22:00', end_time: '06:00', long_job_minutes: 240, enabled: true };

function Editor({ initial, onSave, onCancel, busy }: {
  initial: TimeblockInput; onSave: (b: TimeblockInput) => void; onCancel: () => void; busy: boolean;
}) {
  const [b, setB] = useState(initial);
  const [hours, setHours] = useState(String(initial.long_job_minutes / 60));
  const minutes = Math.round(Number(hours) * 60);
  const valid = b.name.trim() !== '' && b.days.length > 0 && b.start_time !== '' && b.end_time !== '' && Number.isFinite(minutes) && minutes >= 1;
  const toggleDay = (d: number) => setB(x => ({ ...x, days: x.days.includes(d) ? x.days.filter(y => y !== d) : [...x.days, d].sort((p, q) => p - q) }));
  return (
    <div className="card col gap-3" style={{ padding: 16, marginBottom: 12 }}>
      <label className="col gap-1 small">Name
        <input className="input" value={b.name} onChange={e => setB({ ...b, name: e.target.value })} />
      </label>
      <fieldset className="row gap-2 small" style={{ border: 0, padding: 0, margin: 0 }}>
        <legend className="small" style={{ marginBottom: 4 }}>Starts on</legend>
        {DAYS.map((label, d) => (
          <label key={label} className="row gap-1">
            <input type="checkbox" checked={b.days.includes(d)} onChange={() => toggleDay(d)} />{label}
          </label>
        ))}
      </fieldset>
      <div className="row gap-3">
        <label className="col gap-1 small">From
          <input className="input" type="time" value={b.start_time} onChange={e => setB({ ...b, start_time: e.target.value })} />
        </label>
        <label className="col gap-1 small">Until
          <input className="input" type="time" value={b.end_time} onChange={e => setB({ ...b, end_time: e.target.value })} />
        </label>
        <label className="col gap-1 small">Long job = at least (hours)
          <input className="input" inputMode="decimal" value={hours} style={{ width: 90 }} onChange={e => setHours(e.target.value)} />
        </label>
      </div>
      <div className="tiny muted">
        An end before the start runs past midnight into the next day; the same start and end means all day. Times use the Themis timezone (Settings → Print defaults).
      </div>
      <div className="row gap-2">
        <button className="btn primary sm" disabled={busy || !valid}
                onClick={() => onSave({ ...b, name: b.name.trim(), long_job_minutes: minutes })}>Save</button>
        <button className="btn ghost sm" onClick={onCancel}>Cancel</button>
      </div>
    </div>
  );
}

export function TimeblocksPage() {
  const [blocks, setBlocks] = useState<Timeblock[] | null>(null);
  const [editing, setEditing] = useState<number | 'new' | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => getTimeblocks().then(setBlocks).catch((e: unknown) => setError(e instanceof Error ? e.message : 'Could not load')), []);
  useEffect(() => { void load(); }, [load]);

  async function run(work: () => Promise<unknown>) {
    setBusy(true); setError(null);
    try { await work(); setEditing(null); await load(); }
    catch (e) { setError(e instanceof Error ? e.message : 'Save failed'); }
    finally { setBusy(false); }
  }

  return (
    <div>
      <PageHeader title="Priority timeblocks"
                  sub="Windows with few people around (overnight, weekends) in which the queue starts long jobs first, so fewer plates need clearing. Short jobs still run when no long job fits a printer."
                  actions={<button className="btn sm" disabled={editing !== null} onClick={() => setEditing('new')}>Add timeblock</button>} />
      {error && <div className="small" role="alert" style={{ color: 'var(--err)', marginBottom: 8 }}>{error}</div>}
      {editing === 'new' && (
        <Editor initial={BLANK} busy={busy} onCancel={() => setEditing(null)} onSave={b => void run(() => createTimeblock(b))} />
      )}
      {blocks?.length === 0 && editing !== 'new' && <div className="muted small">No timeblocks: the queue always runs in queue order.</div>}
      {blocks?.map(b => editing === b.id ? (
        <Editor key={b.id} initial={{ name: b.name, days: b.days, start_time: b.start_time, end_time: b.end_time, long_job_minutes: b.long_job_minutes, enabled: b.enabled }} busy={busy} onCancel={() => setEditing(null)} onSave={x => void run(() => updateTimeblock(b.id, x))} />
      ) : (
        <div key={b.id} className="row gap-3 small" style={{ padding: '10px 0', borderBottom: '1px solid var(--border-1)', alignItems: 'center' }}>
          <strong>{b.name}</strong>
          {b.active && <span className="pill ok">Active now</span>}
          {!b.enabled && <span className="pill">Off</span>}
          <span className="muted grow">
            {formatDays(b.days)} · {b.start_time}–{b.end_time} · long jobs ≥ {formatThreshold(b.long_job_minutes)} first
          </span>
          <label className="row gap-1">
            <input type="checkbox" aria-label={`Enable ${b.name}`} checked={b.enabled} disabled={busy}
                   onChange={e => void run(() => updateTimeblock(b.id, { enabled: e.target.checked }))} />On
          </label>
          <button className="btn ghost sm" disabled={editing !== null} onClick={() => setEditing(b.id)}>Edit</button>
          <ConfirmButton ariaLabel={`Delete ${b.name}`} disabled={busy} prompt={`Delete the timeblock "${b.name}"?`}
                         onConfirm={() => void run(() => deleteTimeblock(b.id))}>Delete</ConfirmButton>
        </div>
      ))}
    </div>
  );
}
