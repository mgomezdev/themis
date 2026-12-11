// Fleet → expanded printer card: maintenance due on this printer (BIZ-413: overdue amount, queue hold, snooze, mark done with a
// note) and the printer's service history per item.
import { useEffect, useState } from 'react';
import {
  completeMaintenanceItem, getMaintenanceHistory, snoozeMaintenanceItem,
  type MaintenanceHistoryRow, type MaintenanceStatusRow,
} from '../../api/maintenance';
import type { PrinterId } from '../../api/ids';

export const SNOOZE_CHOICES: { hours: number; label: string }[] = [
  { hours: 1, label: '1 hour' }, { hours: 4, label: '4 hours' }, { hours: 24, label: '1 day' }, { hours: 72, label: '3 days' },
];

function DueRow({ row, printerId, onChanged }: { row: MaintenanceStatusRow; printerId: PrinterId; onChanged: () => void }) {
  const [noting, setNoting] = useState(false);
  const [note, setNote] = useState('');
  const [busy, setBusy] = useState(false);
  const run = (p: Promise<unknown>) => {
    setBusy(true);
    p.then(onChanged).catch(console.error).finally(() => setBusy(false));
  };
  const snoozed = row.snoozed_until ? new Date(row.snoozed_until) : null;
  return (
    <div className="col gap-1" data-testid={`maint-due-${row.item_id}`}>
      <div className="row between gap-2">
        <div className="col">
          <div style={{ fontWeight: 500, fontSize: 13 }}>{row.item_name}</div>
          <div className="tiny muted">
            {row.overdue ?? 'due'}
            {row.held && <span className="pill err" style={{ marginLeft: 6, fontSize: 10.5 }}>Holding queue</span>}
            {!row.held && snoozed && <span className="pill" style={{ marginLeft: 6, fontSize: 10.5 }}>
              Snoozed until {snoozed.toLocaleString([], { weekday: 'short', hour: 'numeric', minute: '2-digit' })}</span>}
            {!row.held && !snoozed && row.can_hold && !row.hold_reason && <span style={{ marginLeft: 6 }}>· will hold the queue if left</span>}
          </div>
        </div>
        <div className="row gap-1">
          {row.hold_reason && (
            <select className="select sm" aria-label={`Snooze ${row.item_name}`} value="" disabled={busy}
                    onChange={e => { const h = Number(e.target.value); if (h) run(snoozeMaintenanceItem(printerId, row.item_id, h)); }}>
              <option value="">Snooze…</option>
              {SNOOZE_CHOICES.map(c => <option key={c.hours} value={c.hours}>{c.label}</option>)}
            </select>
          )}
          <button className="btn sm" disabled={busy} onClick={() => setNoting(n => !n)}>Mark done</button>
        </div>
      </div>
      {noting && (
        <div className="row gap-1">
          <input className="input sm grow" placeholder="Note (optional)" value={note} aria-label="Maintenance note"
                 onChange={e => setNote(e.target.value)} />
          <button className="btn primary sm" disabled={busy}
                  onClick={() => run(completeMaintenanceItem(printerId, row.item_id, note.trim() || undefined)
                    .then(() => { setNoting(false); setNote(''); }))}>Save</button>
        </div>
      )}
    </div>
  );
}

export function MaintenanceHistory({ printerId, tick }: { printerId: PrinterId; tick: number }) {
  const [rows, setRows] = useState<MaintenanceHistoryRow[] | null>(null);
  useEffect(() => {
    let alive = true;
    getMaintenanceHistory(printerId).then(r => { if (alive) setRows(r); }).catch(console.error);
    return () => { alive = false; };
  }, [printerId, tick]);
  if (rows === null) return <div className="tiny muted">Loading…</div>;
  if (rows.length === 0) return <div className="tiny muted">No maintenance recorded yet.</div>;
  const byItem = rows.reduce<Record<string, MaintenanceHistoryRow[]>>((acc, r) => { (acc[r.item_name] ??= []).push(r); return acc; }, {});
  return (
    <div className="col gap-2">
      {Object.entries(byItem).map(([name, items]) => (
        <div key={name} className="col gap-1">
          <div style={{ fontWeight: 500, fontSize: 12.5 }}>{name}</div>
          {items.map(h => (
            <div key={h.id} className="tiny muted" data-testid="maint-history-row">
              {new Date(h.done_at).toLocaleDateString()} · {h.print_hours} h · {h.job_count} jobs{h.note ? ` · ${h.note}` : ''}
            </div>
          ))}
        </div>
      ))}
    </div>
  );
}

export function MaintenancePanel({ printerId, dueRows, refetchMaintenance }: {
  printerId: PrinterId; dueRows: MaintenanceStatusRow[]; refetchMaintenance: () => void;
}) {
  const [showHistory, setShowHistory] = useState(false);
  const [tick, setTick] = useState(0);
  const changed = () => { refetchMaintenance(); setTick(t => t + 1); };
  const held = dueRows.some(r => r.held);
  return (
    <div className="card" style={{ padding: 14, background: 'var(--bg-0)', borderColor: dueRows.length ? (held ? 'var(--err)' : 'var(--warn)') : undefined }}>
      <div className="row between" style={{ marginBottom: 10 }}>
        <div className="tag-key">{dueRows.length ? '👷 Maintenance due' : 'Maintenance'}</div>
        <button className="btn ghost sm" onClick={() => setShowHistory(s => !s)}>{showHistory ? 'Hide history' : 'History'}</button>
      </div>
      <div className="col gap-2">
        {dueRows.map(row => <DueRow key={row.item_id} row={row} printerId={printerId} onChanged={changed} />)}
        {dueRows.length === 0 && !showHistory && <div className="tiny muted">Nothing due.</div>}
        {showHistory && <MaintenanceHistory printerId={printerId} tick={tick} />}
      </div>
    </div>
  );
}
