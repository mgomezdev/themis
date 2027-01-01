import { useEffect, useMemo, useState } from 'react';
import { Icons } from './icons';
import { QrCapture } from './QrCapture';
import { ScanTagButton } from './ScanTagButton';
import {
  fetchSpools, resolveLabel, slotPatchForSpool, spoolColor, spoolDisplayName, useInventory, type InvSpool,
} from '../api/inventory';
import { failedWrites, fetchPrinter, fetchPrinters, slotWriteProblem, updatePrinter, type ApiPrinter, type LoadedFilament } from '../api/printers';

const NEW_SLOT = 'new';
const NOT_A_CODE = 'That doesn’t look like a spool code of the active inventory.';
const FILAMENT_CODE = 'That code is for a filament. Scan or enter the code of one spool.';

/**
 * Load a spool into a printer slot from its label or NFC tag: scan the QR (or type/paste the code) or the tag, pick the printer and
 * slot, done. The active inventory provider decodes the label (`resolve-label`); the slot's filament is set from the
 * spool and the spool is linked.
 */
export function ScanSpoolModal({ onClose, onAssigned }: { onClose: () => void; onAssigned?: () => void }) {
  const inventory = useInventory();
  const [spools, setSpools] = useState<InvSpool[] | null>(null);
  const [spoolRef, setSpoolRef] = useState<string | null>(null);
  const [tagSpool, setTagSpool] = useState<InvSpool | null>(null);       // from an NFC tag; entering a code replaces it
  const [badCode, setBadCode] = useState('');
  const [printers, setPrinters] = useState<ApiPrinter[]>([]);
  const [code, setCode] = useState('');
  const [camera, setCamera] = useState(false);
  const [printerId, setPrinterId] = useState<string>('');
  const [slot, setSlot] = useState<string>(NEW_SLOT);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [done, setDone] = useState('');
  const [problem, setProblem] = useState<string | null>(null);       // loaded in Themis, but the printer did not take it

  useEffect(() => {
    let alive = true;
    Promise.all([fetchSpools(), fetchPrinters()])
      .then(([s, p]) => { if (!alive) return; setSpools(s); setPrinters(p); })
      .catch(e => { if (alive) { setSpools([]); setError(e instanceof Error ? e.message : String(e)); } });
    return () => { alive = false; };
  }, []);

  // The provider decodes the code. Answers can arrive out of order while typing: only the latest one counts.
  useEffect(() => {
    const text = code.trim();
    if (!text) { setSpoolRef(null); setBadCode(''); return; }
    let alive = true;
    resolveLabel(text)
      .then(({ spool_ref: ref, material_ref: material }) => {
        if (!alive) return;
        setSpoolRef(ref);
        setBadCode(ref != null ? '' : material != null ? FILAMENT_CODE : NOT_A_CODE);
      })
      .catch(() => { if (alive) { setSpoolRef(null); setBadCode(NOT_A_CODE); } });
    return () => { alive = false; };
  }, [code]);

  const codeSpool = useMemo(() => (spoolRef != null ? spools?.find(s => s.ref === spoolRef) ?? null : null), [spools, spoolRef]);
  const spool = tagSpool ?? codeSpool;
  const enterCode = (text: string) => { setTagSpool(null); setCode(text); };
  const printer = printers.find(p => String(p.id) === printerId) ?? null;

  const slotLabel = (s: LoadedFilament) => `T${s.slot} — ${s.name || s.type || 'empty'}`;

  async function assign() {
    if (!spool || !printer) return;
    setBusy(true); setError('');
    try {
      // Re-read the printer: an AMS update may have landed since the dialog opened, and the PATCH replaces the whole list.
      const latest = await fetchPrinter(printer.id);
      const slots = [...(latest.loaded_filaments ?? [])];
      const idx = slot === NEW_SLOT ? -1 : slots.findIndex(s => String(s.slot) === slot);
      const current = idx >= 0 ? slots[idx] : undefined;
      const patch = slotPatchForSpool(spool, inventory.id ?? '', latest.machine_profile, current);
      if (idx >= 0) {
        slots[idx] = { ...current!, ...patch };
      } else {
        const next = slots.reduce((m, s) => Math.max(m, s.slot + 1), 0);
        slots.push({ slot: next, filament_id: null, name: '', manufacturer: null, type: '', subtype: null, color: '', ...patch });
      }
      setProblem(slotWriteProblem(failedWrites(await updatePrinter(printer.id, { loaded_filaments: slots }))));
      setDone(`Loaded ${spoolDisplayName(spool)} into ${printer.name}.`);
      onAssigned?.();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally { setBusy(false); }
  }

  return (
    <div onClick={onClose} style={{ position: 'fixed', inset: 0, background: 'var(--scrim)', zIndex: 200,
                                     display: 'grid', placeItems: 'center', padding: 16 }}>
      <div onClick={e => e.stopPropagation()} className="card" role="dialog" aria-label="Scan spool"
           style={{ width: 'min(440px, 100%)', maxHeight: '90vh', overflowY: 'auto', padding: 20 }}>
        <div className="row between" style={{ marginBottom: 12 }}>
          <div style={{ fontSize: 15, fontWeight: 600 }}>Load a spool</div>
          <button className="btn ghost icon sm" aria-label="Close" onClick={onClose}>{Icons.x}</button>
        </div>

        {done ? (
          <div className="col gap-3">
            <div role="status" style={{ color: 'var(--ok)', fontSize: 13 }}>{done}</div>
            {problem && <div role="alert" className="notice warn">{problem}</div>}
            <button className="btn primary" onClick={onClose}>Done</button>
          </div>
        ) : (
          <div className="col gap-3">
            <button className="btn" onClick={() => setCamera(c => !c)}>
              {Icons.camera} {camera ? 'Stop scanning' : 'Scan QR code'}
            </button>
            <ScanTagButton label="Scan NFC tag" showLabel onSpool={s => { setCamera(false); setCode(''); setTagSpool(s); }} />
            {camera && <QrCapture onCode={text => { enterCode(text); setCamera(false); }} />}

            <label className="col gap-1">
              <span className="label">Spool code</span>
              <input className="input" placeholder="Scan, or type the code or paste its link" value={code}
                     onChange={e => enterCode(e.target.value)} aria-label="Spool code" />
            </label>

            {spools === null ? <div className="muted small">Loading spools…</div>
              : code.trim() && badCode ? <div style={{ color: 'var(--warn)', fontSize: 12 }}>{badCode}</div>
              : spoolRef != null && !spool ? <div style={{ color: 'var(--warn)', fontSize: 12 }}>Spool #{spoolRef} isn’t in the inventory.</div>
              : spool && (
                <div data-testid="scanned-spool" className="row gap-3"
                     style={{ padding: 10, border: '1px solid var(--border-1)', background: 'var(--bg-0)' }}>
                  <span style={{ width: 22, height: 22, borderRadius: '50%', flexShrink: 0,
                                 background: spoolColor(spool) }} />
                  <div className="col min-0">
                    <div style={{ fontSize: 14, fontWeight: 500 }}>#{spool.ref} {spoolDisplayName(spool)} · {spool.material?.material ?? '—'}</div>
                    <div className="small muted">
                      {spool.remaining_g != null ? `${Math.round(spool.remaining_g)}g left` : 'weight not tracked'}{spool.unsynced ? ' (not yet synced)' : ''}{spool.location?.trim() ? ` · Stored at ${spool.location.trim()}` : ''}
                    </div>
                  </div>
                </div>
              )}

            {spool && (
              <>
                <label className="col gap-1">
                  <span className="label">Printer</span>
                  <select className="select" value={printerId} aria-label="Printer"
                          onChange={e => { setPrinterId(e.target.value); setSlot(NEW_SLOT); }}>
                    <option value="">Choose a printer…</option>
                    {printers.map(p => <option key={p.id} value={p.id}>{p.name}</option>)}
                  </select>
                </label>
                {printer && (
                  <label className="col gap-1">
                    <span className="label">Slot</span>
                    <select className="select" value={slot} aria-label="Slot" onChange={e => setSlot(e.target.value)}>
                      {(printer.loaded_filaments ?? []).map(s => <option key={s.slot} value={String(s.slot)}>{slotLabel(s)}</option>)}
                      <option value={NEW_SLOT}>New slot</option>
                    </select>
                  </label>
                )}
                <button className="btn primary" disabled={!printer || busy} onClick={() => void assign()}>
                  {busy ? 'Loading…' : 'Load into printer'}
                </button>
              </>
            )}
            {error && <div role="alert" style={{ color: 'var(--err)', fontSize: 12 }}>{error}</div>}
          </div>
        )}
      </div>
    </div>
  );
}
