import { useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { createReprint, previewReprint, type ReprintItem } from '../api/projects';
import type { ProjectId, ProjectItemId } from '../api/ids';
import { describeAsk, normColor } from '../lib/filamentAsk';

interface Props {
  projectId: ProjectId;
  projectName: string;
  onClose: () => void;
}

const MAX_QTY = 100000;   // the server's limit per item

const asAsk = (f: ReprintItem['filament']) => ({
  filament_manufacturer: f.manufacturer, filament_type: f.type, filament_subtype: f.subtype, filament_color: f.color,
});

/** The printer + profile line of a row, or null when nothing is known. */
function printedOn(it: ReprintItem): string | null {
  const printer = it.model_label ?? it.printer_name;
  // "" = the printer's own default profile; null = not known (no print record)
  const profile = it.process_profile === '' ? 'Printer default' : it.process_profile;
  return [printer, profile].filter(Boolean).join(' · ') || null;
}

/** Where a row's prefilled values came from. */
function SourcePill({ item }: { item: ReprintItem }) {
  if (item.source === 'snapshot' && item.settings_as_printed) {
    return <span className="pill ok" title={`From job #${item.job_id}`}>As printed</span>;
  }
  if (item.source === 'snapshot') {
    return <span className="pill warn" title={`Filament from job #${item.job_id}. Parts of its group printed with different settings, so the group's current printers and settings are used.`}>
      Filament as printed, group settings
    </span>;
  }
  if (item.source === 'no_match') {
    return <span className="pill warn" title={`Job #${item.job_id} printed with several filaments; this part's own was not recorded. Its saved ask is used.`}>
      Filament not recorded
    </span>;
  }
  return item.job_id
    ? <span className="pill" title="Printed before Themis saved print details">Saved ask, no print record</span>
    : <span className="pill" title="Never printed">Not printed yet</span>;
}

/**
 * Reprint a project exactly: every item with what it printed with (filament, printer model, process profile), from the snapshot saved
 * when it printed. Untick parts or change quantities, then the reprint opens in the Builder as a new planning project, where any
 * value can still be changed before it is queued.
 */
export function ReprintDialog({ projectId, projectName, onClose }: Props) {
  const [items, setItems] = useState<ReprintItem[] | null>(null);
  // the typed text per item, so the field can be cleared while editing; read as a whole number >= 1 (`count`)
  const [qty, setQty] = useState<Record<number, string>>({});
  const [off, setOff] = useState<Set<ProjectItemId>>(new Set());
  const [name, setName] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const navigate = useNavigate();
  const dialogRef = useRef<HTMLDivElement>(null);

  // focus moves into the dialog on open and back to whatever opened it on close
  useEffect(() => {
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    dialogRef.current?.focus();
    return () => opener?.focus();
  }, []);

  useEffect(() => {
    previewReprint(projectId)
      .then(p => {
        setItems(p.items);
        setQty(Object.fromEntries(p.items.map(i => [i.item_id, String(i.quantity)])));
      })
      .catch(e => setError(e instanceof Error ? e.message : String(e)));
  }, [projectId]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape' && !busy) onClose(); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [busy, onClose]);

  const picked = (items ?? []).filter(i => !off.has(i.item_id));
  const count = (id: ProjectItemId) => Math.min(MAX_QTY, Math.max(1, parseInt(qty[id] ?? '', 10) || 1));
  const partCount = picked.reduce((n, i) => n + count(i.item_id), 0);
  const unknown = picked.filter(i => i.source !== 'snapshot' || !i.settings_as_printed).length;

  function toggle(id: ProjectItemId, on: boolean) {
    setOff(prev => { const n = new Set(prev); if (on) n.delete(id); else n.add(id); return n; });
  }

  async function submit() {
    setBusy(true);
    setError(null);
    try {
      const created = await createReprint(projectId, picked.map(i => ({ item_id: i.item_id, quantity: count(i.item_id) })), name);
      navigate(`/projects/${created.id}/edit`);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setBusy(false);
    }
  }

  return (
    <div
      style={{ position: 'fixed', inset: 0, zIndex: 1000, background: 'var(--scrim)', display: 'flex', alignItems: 'center', justifyContent: 'center' }}
      onClick={e => { if (e.target === e.currentTarget && !busy) onClose(); }}
    >
      <div role="dialog" aria-modal="true" aria-labelledby="reprint-title" className="card" ref={dialogRef} tabIndex={-1}
           style={{ width: 640, maxWidth: '94vw', maxHeight: '88vh', padding: 20, display: 'flex', flexDirection: 'column', gap: 14 }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'baseline', gap: 12 }}>
          <div>
            <h3 id="reprint-title" style={{ margin: 0, fontSize: 15, fontWeight: 600 }}>Reprint {projectName}</h3>
            <div className="muted small" style={{ marginTop: 4 }}>Same files, settings and filament as last time. Untick what you don't need.</div>
          </div>
          <button className="btn ghost icon sm" aria-label="Close" onClick={onClose} disabled={busy}>&#x2715;</button>
        </div>

        {items === null && !error && <div className="muted small">Loading…</div>}
        {items !== null && items.length === 0 && <div className="muted small">This project has no parts to reprint.</div>}

        {items !== null && items.length > 0 && (
          <div style={{ overflowY: 'auto', display: 'flex', flexDirection: 'column', border: '1px solid var(--border-1)', borderRadius: 4 }}>
            {items.map(it => {
              const on = !off.has(it.item_id);
              const where = printedOn(it);
              const hex = normColor(it.filament.color);
              return (
                <div key={it.item_id} data-testid={`reprint-item-${it.item_id}`}
                     style={{ display: 'grid', gridTemplateColumns: 'auto 1fr auto', gap: '4px 12px', alignItems: 'center',
                              padding: '10px 12px', borderBottom: '1px solid var(--border-1)', opacity: on ? 1 : 0.45 }}>
                  <input type="checkbox" id={`reprint-pick-${it.item_id}`} checked={on} disabled={busy}
                         aria-label={`Reprint ${it.file_name}`} onChange={e => toggle(it.item_id, e.target.checked)} />
                  <label htmlFor={`reprint-pick-${it.item_id}`}
                         style={{ fontSize: 13, fontWeight: 500, color: 'var(--text-1)', overflow: 'hidden', textOverflow: 'ellipsis',
                                  whiteSpace: 'nowrap', cursor: 'pointer' }}>
                    {it.file_name}
                  </label>
                  <span className="row" style={{ gap: 6 }}>
                    <span className="muted small">×</span>
                    <input type="number" className="input" min={1} max={MAX_QTY} step={1} value={qty[it.item_id] ?? '1'} disabled={!on || busy}
                           aria-label={`Quantity of ${it.file_name}`} style={{ width: 64, textAlign: 'center' }}
                           onChange={e => setQty(q => ({ ...q, [it.item_id]: e.target.value }))}
                           onBlur={() => setQty(q => ({ ...q, [it.item_id]: String(count(it.item_id)) }))} />
                  </span>
                  <span />
                  <span className="row small" style={{ gap: 8, flexWrap: 'wrap', gridColumn: '2 / 4', color: 'var(--text-1)' }}>
                    <span className="swatch" style={hex ? { ['--c' as string]: `#${hex}` } : undefined} />
                    <span>{describeAsk(asAsk(it.filament))}</span>
                    {where && <span className="muted">· {where}</span>}
                    <SourcePill item={it} />
                  </span>
                </div>
              );
            })}
          </div>
        )}

        {items !== null && items.length > 0 && (
          <div className="row" style={{ gap: 10 }}>
            <input className="input grow" placeholder={`${projectName} — reprint`} value={name} disabled={busy}
                   aria-label="Name of the new project" onChange={e => setName(e.target.value)} />
          </div>
        )}

        {error && <div role="alert" style={{ fontSize: 12, color: 'var(--err)' }}>{error}</div>}

        <div className="row" style={{ justifyContent: 'space-between', gap: 8 }}>
          <span className="muted small">
            {picked.length === 0 ? 'Pick at least one part.'
              : `${picked.length} ${picked.length === 1 ? 'file' : 'files'}, ${partCount} ${partCount === 1 ? 'part' : 'parts'}`
                + (unknown ? ` · ${unknown} not as printed, check ${unknown === 1 ? 'it' : 'them'}` : '')
                + '. Opens in the Builder to review, then queue.'}
          </span>
          <div className="row" style={{ gap: 8 }}>
            <button className="btn sm" onClick={onClose} disabled={busy}>Cancel</button>
            <button className="btn primary sm" onClick={() => void submit()} disabled={busy || picked.length === 0}>
              {busy ? 'Creating…' : 'Create reprint'}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
