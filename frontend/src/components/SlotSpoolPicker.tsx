import { useEffect, useRef, useState, useMemo } from 'react';
import type { LoadedFilament } from '../api/printers';
import type { InvSpool } from '../api/inventory';
import {
  activeSlotRef, profileLinks, remainingLabel, resolveLabel, slotPatchForSpool, spoolColor, spoolDetail, spoolDisplayName, spoolMatches, spoolRowLabel,
} from '../api/inventory';
import { slotBinding } from '../api/printers';
import { SUBTYPES } from '../lib/filamentAsk';
import { ColorField } from './ColorField';
import { ScanCodeButton } from './ScanCodeButton';
import { ScanTagButton } from './ScanTagButton';
import { LOOKUP_FAILED, codeProblem, useLabelCode } from './useLabelCode';

export interface SlotSpoolPickerProps {
  slot: LoadedFilament;
  printerPreset: string | null;
  /** The active inventory provider's id (a spool is bound as `{provider, spool_ref}`). */
  provider: string;
  spools: InvSpool[];
  filamentProfiles: string[];
  onChange: (patch: Partial<LoadedFilament>) => void;
  /** The bound spool's material differs from what the printer reports for this slot: the queue skips the slot until it is fixed. */
  conflict?: boolean;
  /** The printer has no filament set for this slot, though a spool is bound to it. */
  undescribed?: boolean;
  /** Set the slot on the printer to the bound spool (only for a printer that can take it). Rejects with the printer's reason. */
  setOnPrinter?: () => Promise<void>;
  /** The provider can decode labels: a spool can also be picked by its link or label code, pasted or scanned. */
  canScan?: boolean;
}

export function SlotSpoolPicker({
  slot, printerPreset, provider, spools, filamentProfiles, onChange, conflict = false, undescribed = false, setOnPrinter, canScan = false,
}: SlotSpoolPickerProps) {
  const [query, setQuery] = useState('');
  const [open, setOpen] = useState(false);
  const [scanProblem, setScanProblem] = useState('');
  const [scanning, setScanning] = useState(false);
  const [sending, setSending] = useState(false);
  const [sendProblem, setSendProblem] = useState('');
  const inputRef = useRef<HTMLInputElement>(null);
  const scan = useRef(0);
  // A scan's answer is for this slot as it was. Rows are matched by position, so after a change or a removed row it could land
  // in the wrong slot: drop it.
  const dropScan = () => { scan.current++; setScanning(false); };
  useEffect(() => dropScan, [slot]);
  const lookup = useLabelCode(canScan ? query : '');

  const boundRef = activeSlotRef(slot, provider);
  const binding = slotBinding(slot);
  const selectedSpool = useMemo(() => spools.find(s => s.ref === boundRef) ?? null, [spools, boundRef]);

  const isCustom = !binding;
  const isDegraded = !isCustom && !selectedSpool;
  const showCombobox = spools.length > 0;

  const resolvedProfiles = useMemo(() => {
    if (!selectedSpool || !printerPreset) return null;
    const profiles = profileLinks(selectedSpool.material)[printerPreset];
    return profiles && profiles.length > 0 ? profiles : null;
  }, [selectedSpool, printerPreset]);

  const hit = lookup.status === 'done' ? lookup.hit : null;
  const byCode = lookup.status !== 'idle';
  const filtered = useMemo(() => {
    return spools
      .filter(s => {
        if (byCode) return !!hit && (hit.spool_ref != null ? s.ref === hit.spool_ref : hit.material_ref != null && s.material_ref === hit.material_ref);
        return spoolMatches(s, query);
      })
      .sort((a, b) => spoolDisplayName(a).toLowerCase().localeCompare(spoolDisplayName(b).toLowerCase()));
  }, [spools, query, byCode, hit]);

  const emptyNote = lookup.status === 'pending' ? 'Looking up the code…'
    : lookup.status === 'failed' ? LOOKUP_FAILED
    : hit ? (hit.material_ref != null ? `No spool of filament #${hit.material_ref} in the inventory.` : codeProblem(hit))
    : 'No spools match';

  function pickSpool(spool: InvSpool) {
    onChange(slotPatchForSpool(spool, provider, printerPreset, slot));
    dropScan();
    setScanProblem('');
    setQuery('');
    setOpen(false);
  }

  /** A scan is a whole code, so its spool is picked at once; a filament link lists that filament's spools to choose from. */
  async function onScanned(text: string) {
    const mine = ++scan.current;
    setScanProblem(''); setScanning(true);
    try {
      const found = await resolveLabel(text);
      if (scan.current !== mine) return;
      const spool = spools.find(s => s.ref === found.spool_ref);
      if (spool) pickSpool(spool);
      else if (found.material_ref != null && !selectedSpool) { setQuery(text); inputRef.current?.focus(); }     // focus opens the list
      else setScanProblem(found.material_ref != null ? 'That code is for a filament, not one spool. Clear the spool to choose one of that filament.' : codeProblem(found));
    } catch { if (scan.current === mine) setScanProblem(LOOKUP_FAILED); }
    finally { if (scan.current === mine) setScanning(false); }
  }

  async function sendToPrinter() {
    setSending(true); setSendProblem('');
    try { await setOnPrinter!(); }
    catch (e) { setSendProblem(e instanceof Error ? e.message : 'Setting the slot failed.'); }
    finally { setSending(false); }
  }

  function clearSpool() {
    onChange({ inventory: null, filament_profile: null });
    dropScan();
    setScanProblem('');
    setQuery('');
    setOpen(false);
  }

  const sendBox = (
    <>
      {setOnPrinter && (
        <div style={{ marginTop: 6 }}>
          If this spool is in the slot, <button className="btn sm" disabled={sending} onClick={() => void sendToPrinter()}>
            {sending ? 'Setting…' : 'Set it on the printer'}
          </button>
        </div>
      )}
      {sendProblem && <div role="alert" style={{ marginTop: 6 }}>{sendProblem}</div>}
    </>
  );

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
      {conflict && !isCustom && (
        <div className="tone-err tint tone-text" data-testid="slot-conflict" style={{ fontSize: 12, padding: '4px 8px', borderRadius: 6 }}>
          The bound spool differs from what the printer reports for this slot, so jobs skip it. Rebind the right spool, or unbind this one.
          {sendBox}
        </div>
      )}
      {undescribed && !conflict && !isCustom && setOnPrinter && (
        <div className="tone-warn tint tone-text" data-testid="slot-undescribed" style={{ fontSize: 12, padding: '4px 8px', borderRadius: 6 }}>
          The printer has no filament set for this slot.
          {sendBox}
        </div>
      )}
      {isDegraded && (
        <div className="tone-warn tint tone-text" style={{ fontSize: 12, padding: '4px 8px', borderRadius: 6 }}>
          {binding && binding.provider !== provider
            ? `Spool #${binding.ref} belongs to another inventory (${binding.provider}), which isn't the active one`
            : `Spool #${binding?.ref} not found in the inventory`}
        </div>
      )}

      {showCombobox && (
        <div style={{ position: 'relative' }}>
          <div className="code-row">
          {selectedSpool ? (
            <div style={{
              display: 'flex', alignItems: 'center', gap: 8,
              padding: '7px 10px', background: 'var(--bg-0)',
              border: '1px solid var(--border-1)', borderRadius: 8,
            }}>
              <span style={{ width: 12, height: 12, borderRadius: '50%', background: spoolColor(selectedSpool), flexShrink: 0 }} />
              <span style={{ flex: 1, fontSize: 13, color: 'var(--text-1)' }}>
                {spoolRowLabel(selectedSpool)} — {remainingLabel(selectedSpool) ?? '— remaining'}
                {selectedSpool.location?.trim() && (
                  <span data-testid="spool-location" className="muted" style={{ display: 'block', fontSize: 12 }}>
                    Stored at {selectedSpool.location.trim()}
                  </span>
                )}
              </span>
              <button
                onClick={clearSpool}
                aria-label="Clear spool selection"
                style={{ background: 'none', border: 'none', cursor: 'pointer', color: 'var(--text-3)', fontSize: 16, padding: 0, lineHeight: 1 }}
              >×</button>
            </div>
          ) : (
            <input
              ref={inputRef}
              className="input"
              placeholder={canScan ? 'Search spools or paste a link…' : 'Search spools…'}
              value={query}
              onChange={e => setQuery(e.target.value)}
              onFocus={() => setOpen(true)}
              onBlur={() => setTimeout(() => setOpen(false), 150)}
              onKeyDown={e => { if (e.key === 'Enter' && hit && filtered.length === 1) { e.preventDefault(); pickSpool(filtered[0]!); } }}
            />
          )}
          {canScan && <ScanCodeButton label="Scan a spool label" onCode={text => void onScanned(text)} />}
          <ScanTagButton label="Scan a spool's NFC tag" onSpool={pickSpool} />
          </div>
          {scanning && <div role="status" className="picker-note">Looking up the code…</div>}
          {scanProblem && <div role="alert" className="notice warn">{scanProblem}</div>}

          {open && !selectedSpool && (
            <div style={{
              position: 'absolute', top: '100%', left: 0, right: 0, zIndex: 50,
              background: 'var(--bg-1)', border: '1px solid var(--border-2)',
              borderRadius: 8, marginTop: 4,
              boxShadow: '0 4px 12px rgba(0,0,0,0.15)',
              maxHeight: 240, overflowY: 'auto',
            }}>
              <div
                onMouseDown={clearSpool}
                style={{ padding: '9px 14px', cursor: 'pointer', fontSize: 13, color: 'var(--text-3)', borderBottom: '1px solid var(--border-1)' }}
                onMouseEnter={e => (e.currentTarget.style.background = 'var(--bg-2)')}
                onMouseLeave={e => (e.currentTarget.style.background = '')}
              >
                Custom
              </div>
              {filtered.length === 0 && <div className="picker-note">{emptyNote}</div>}
              {filtered.map(spool => (
                <div
                  key={spool.ref}
                  onMouseDown={() => pickSpool(spool)}
                  style={{ padding: '9px 14px', cursor: 'pointer', display: 'flex', alignItems: 'center', gap: 8, fontSize: 13 }}
                  onMouseEnter={e => (e.currentTarget.style.background = 'var(--bg-2)')}
                  onMouseLeave={e => (e.currentTarget.style.background = '')}
                >
                  <span style={{ width: 12, height: 12, borderRadius: '50%', background: spoolColor(spool), flexShrink: 0 }} />
                  <span className="grow">{spoolRowLabel(spool)}</span>
                  <span className="muted" style={{ fontSize: 12 }}>{spoolDetail(spool)}</span>
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {(isCustom || isDegraded) && (
        <>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
            <input
              className="input"
              aria-label={`Manufacturer for slot ${slot.slot + 1}`}
              placeholder="Manufacturer"
              style={{ flex: '1 1 120px' }}
              value={slot.manufacturer ?? ''}
              onChange={e => onChange({ manufacturer: e.target.value || null })}
            />
            <input
              className="input"
              aria-label={`Type for slot ${slot.slot + 1}`}
              placeholder="Type (e.g. PLA)"
              style={{ flex: '1 1 90px' }}
              value={slot.type}
              onChange={e => onChange({ type: e.target.value, subtype: e.target.value.trim() ? (slot.subtype || 'standard') : null })}
            />
            <select
              className="select"
              aria-label={`Subtype for slot ${slot.slot + 1}`}
              style={{ flex: '1 1 90px' }}
              disabled={!slot.type.trim()}
              value={slot.type.trim() ? slot.subtype || 'standard' : ''}
              onChange={e => onChange({ subtype: e.target.value })}
            >
              {!slot.type.trim() && <option value="">—</option>}
              {[...SUBTYPES.filter(s => s !== 'any'), ...(slot.subtype && !SUBTYPES.includes(slot.subtype) ? [slot.subtype] : [])]
                .map(s => <option key={s} value={s}>{s}</option>)}
            </select>
          </div>
          <ColorField
            testId={`slot-${slot.slot}-color`} label={`Color for slot ${slot.slot + 1}`} placeholder="Color (e.g. white)"
            value={slot.color}
            onChange={color => onChange({ color })}
          />
          <select
            className="select"
            aria-label={`Filament profile for slot ${slot.slot + 1}`}
            value={slot.filament_profile ?? ''}
            onChange={e => onChange({ filament_profile: e.target.value || null })}
          >
            <option value="">— no filament profile —</option>
            {filamentProfiles.map(p => <option key={p} value={p}>{p}</option>)}
          </select>
        </>
      )}

      {!isCustom && !isDegraded && selectedSpool && (
        <>
          <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
            <div style={{
              flex: 1, padding: '7px 10px', background: 'var(--bg-0)',
              border: '1px solid var(--border-1)', borderRadius: 8, fontSize: 13, color: 'var(--text-1)',
            }}>
              {[selectedSpool.material?.vendor, selectedSpool.material?.material, selectedSpool.material?.subtype]
                .filter(Boolean).join(' ') || '—'}
            </div>
            <div style={{
              width: 34, height: 34, borderRadius: 8, flexShrink: 0,
              background: spoolColor(selectedSpool), border: '1px solid var(--border-1)',
            }} />
          </div>
          <select
            className="select"
            aria-label={`Filament profile for slot ${slot.slot + 1}`}
            value={slot.filament_profile ?? ''}
            onChange={e => onChange({ filament_profile: e.target.value || null })}
          >
            <option value="">— select filament profile —</option>
            {(resolvedProfiles ?? filamentProfiles).map(p => <option key={p} value={p}>{p}</option>)}
          </select>
          {!resolvedProfiles && (
            <div style={{ fontSize: 11, color: 'var(--text-3)' }}>No mapped profiles — select manually</div>
          )}
        </>
      )}
    </div>
  );
}
