import { useEffect, useRef, useState } from 'react';
import { CAP, fetchSpools, materialDisplayName, resolveLabel, useInventory, type InvMaterial, type InvSpool } from '../api/inventory';
import { ScanCodeButton } from './ScanCodeButton';
import { ScanTagButton } from './ScanTagButton';
import { LOOKUP_FAILED, codeProblem } from './useLabelCode';

const noFilament = (spool: InvSpool) => `Spool #${spool.ref} has no filament set.`;

/** Choose an inventory material: from the list, or by a spool's or filament's link or label code, pasted or scanned. */
export function MaterialFill({ id, materials, onPick }: { id: string; materials: InvMaterial[]; onPick: (m: InvMaterial) => void }) {
  const canScan = useInventory().has(CAP.LABEL_SCAN);
  const [code, setCode] = useState('');
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState('');
  const pick = useRef(onPick);                               // the answer comes later: use the form as it is then, not as it was
  pick.current = onPick;
  const lookup = useRef(0);                                  // only the latest lookup may answer; unmounting ends them all
  useEffect(() => () => { lookup.current = -1; }, []);

  async function fill(text: string) {
    if (!text.trim()) return;
    const mine = ++lookup.current;
    setBusy(true); setProblem('');
    let found: InvMaterial | null = null;
    let failure = '';
    try {
      const hit = await resolveLabel(text.trim());
      const spool = hit.spool_ref != null ? (await fetchSpools()).find(s => s.ref === hit.spool_ref) : undefined;
      found = hit.spool_ref != null
        ? spool?.material ?? null
        : materials.find(m => m.ref === hit.material_ref) ?? null;
      if (!found) failure = spool ? noFilament(spool) : codeProblem(hit);
    } catch { failure = LOOKUP_FAILED; }
    if (lookup.current !== mine) return;
    setBusy(false);
    if (found) pick.current(found);
    else setProblem(failure);
  }

  function fillFromTag(spool: InvSpool) {
    lookup.current++;                                        // a code still being looked up must not answer over the tag
    setBusy(false); setCode('');
    setProblem(spool.material ? '' : noFilament(spool));
    if (spool.material) onPick(spool.material);
  }

  return (
    <div className="col gap-2">
      <select
        data-testid={`${id}-material`} aria-label="Fill from material" className="select fs-sm" defaultValue=""
        onChange={e => { const m = materials.find(x => x.ref === e.target.value); if (m) onPick(m); }}
      >
        <option value="">— fill from a material —</option>
        {materials.filter(m => !m.archived).map(m => (
          <option key={m.ref} value={m.ref}>
            {materialDisplayName(m)}{m.material ? ` (${m.material}${m.subtype && m.subtype !== 'standard' ? ` ${m.subtype}` : ''})` : ''}
          </option>
        ))}
      </select>
      {canScan && (
        <div className="code-row">
          <input className="input fs-sm" aria-label="Spool or filament link" placeholder="or paste a spool or filament link" value={code}
                 onChange={e => { setCode(e.target.value); setProblem(''); }}
                 onKeyDown={e => { if (e.key === 'Enter') { e.preventDefault(); void fill(code); } }} />
          <button type="button" className="btn" disabled={busy || !code.trim()} onClick={() => void fill(code)}>{busy ? 'Looking up…' : 'Use'}</button>
          <ScanCodeButton label="Scan a spool or filament label" onCode={text => { setCode(text); void fill(text); }} />
          <ScanTagButton label="Scan a spool's NFC tag" onSpool={fillFromTag} />
        </div>
      )}
      {problem && <div role="alert" className="notice warn">{problem}</div>}
    </div>
  );
}
