// What an assembly is made of: parts with quantities (a part can be an assembly itself), and the totals over all of it.
import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { getPartContents, setPartComponents, useParts, type Part, type PartContents, type PartLine } from '../../api/parts';
import type { PartId } from '../../api/ids';
import { fmtMoney } from '../../data/helpers';
import { KIND_LABEL, matchesPart, mustChoose } from '../../lib/partLibrary';
import { Icons } from '../icons';
import { LoadError } from '../ui';

const SHOWN = 30;

function lineState(line: PartLine): React.ReactNode {
  if (line.kind === 'purchased') return line.unit_cost != null ? `Bought, ${fmtMoney(line.unit_cost * line.quantity)}` : 'Bought';
  if (line.file_id !== null) return line.files.find(f => f.file_id === line.file_id)?.filename ?? 'Has a file';
  if (mustChoose(line)) return `${line.files.length} files, you choose in the project`;
  return <span className="text-warn">{line.files.length ? 'File missing on disk' : 'No file yet'}</span>;
}

function Totals({ part }: { part: Part }) {
  const [contents, setContents] = useState<PartContents | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [tick, setTick] = useState(0);
  useEffect(() => {
    let live = true;
    getPartContents(part.id).then(c => { if (live) { setContents(c); setError(null); } })
      .catch(e => live && setError(e instanceof Error ? e.message : String(e)));
    return () => { live = false; };
  }, [part, tick]);
  if (error) return <LoadError what="the totals" error={error} onRetry={() => setTick(t => t + 1)} />;
  if (!contents || contents.lines.length === 0) return null;
  const bought = contents.lines.filter(l => l.kind === 'purchased' && l.unit_cost != null);
  return (
    <section className="card col gap-3 part-card" aria-label="Everything in it">
      <h2 className="jd-card-title jd-flush">Everything in one {part.name}</h2>
      <ul className="part-lines">
        {contents.lines.map(l => (
          <li key={l.part_id} className="row gap-3 part-line">
            <span className="mono small part-qty-total">{l.quantity} ×</span>
            <span className="col min-0 grow">
              <Link className="builder-item-name part-link-to" to={`/parts/${l.part_id}`}>{l.name}</Link>
              <span className="tiny muted builder-item-name">{lineState(l)}</span>
            </span>
          </li>
        ))}
      </ul>
      {bought.length > 0 && <span className="small muted">Bought parts: {fmtMoney(bought.reduce((s, l) => s + l.unit_cost! * l.quantity, 0))}</span>}
    </section>
  );
}

export function PartContentsEditor({ part, onChange }: { part: Part; onChange: (part: Part) => void }) {
  const { parts, status, error: loadError, refetch } = useParts();
  const [adding, setAdding] = useState(false);
  const [search, setSearch] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Quantities being typed: saved when the field is left, so "12" isn't first saved as 1.
  const [typed, setTyped] = useState<ReadonlyMap<PartId, string>>(new Map());

  async function save(next: { part_id: PartId; quantity: number }[]) {
    setBusy(true);
    setError(null);
    try {
      onChange(await setPartComponents(part.id, next));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setTyped(new Map());
      setBusy(false);
    }
  }
  const current = part.components.map(c => ({ part_id: c.id, quantity: c.quantity }));
  const inIt = new Set(current.map(c => c.part_id));
  const addable = parts.filter(p => p.id !== part.id && !inIt.has(p.id) && matchesPart(p, search));
  const commit = (id: PartId, was: number) => {
    const n = parseInt(typed.get(id) ?? '');
    if (Number.isFinite(n) && n >= 1 && n !== was) void save(current.map(c => (c.part_id === id ? { ...c, quantity: n } : c)));
    else setTyped(new Map());
  };

  return (
    <>
      <section className="card col gap-3 part-card" aria-label="Made of">
        <div className="row between gap-2">
          <h2 className="jd-card-title jd-flush">Made of</h2>
          {!adding && <button className="btn sm" onClick={() => { setError(null); setAdding(true); }}>{Icons.plus} Add parts</button>}
        </div>
        {part.components.length === 0 && !adding && <span className="small muted">Nothing in it yet. Add the parts it is made of.</span>}
        {part.components.length > 0 && (
          <ul className="part-lines">
            {part.components.map(c => (
              <li key={c.id} className="row gap-3 part-line">
                <input className="input part-qty" type="number" min={1} max={10000} aria-label={`How many ${c.name}`} disabled={busy}
                       value={typed.get(c.id) ?? String(c.quantity)} onChange={e => setTyped(new Map(typed).set(c.id, e.target.value))}
                       onBlur={() => commit(c.id, c.quantity)} onKeyDown={e => { if (e.key === 'Enter') e.currentTarget.blur(); }} />
                <span className="col min-0 grow">
                  <Link className="builder-item-name part-link-to" to={`/parts/${c.id}`}>{c.name}</Link>
                  <span className="tiny muted">{KIND_LABEL[c.kind]}</span>
                </span>
                <button className="btn ghost sm" disabled={busy} aria-label={`Take out ${c.name}`}
                        onClick={() => void save(current.filter(x => x.part_id !== c.id))}>Take out</button>
              </li>
            ))}
          </ul>
        )}
        {adding && (
          <div className="col gap-2 part-link">
            <div className="row gap-2">
              <input className="input grow min-0" autoFocus placeholder="Search parts…" aria-label="Search parts" value={search} onChange={e => setSearch(e.target.value)} />
              <button className="btn ghost sm" onClick={() => { setAdding(false); setSearch(''); }}>Done</button>
            </div>
            {status === 'error' && <LoadError what="the part library" error={loadError} onRetry={refetch} />}
            {status === 'ready' && addable.length === 0 && <span className="small muted">{search.trim() ? 'No matching parts' : 'No other parts in the library'}</span>}
            <ul className="part-picker-list" aria-label="Parts to add">
              {addable.slice(0, SHOWN).map(p => (
                <li key={p.id}>
                  <button className="part-row" disabled={busy} title={`Add ${p.name}`} onClick={() => void save([...current, { part_id: p.id, quantity: 1 }])}>
                    <span className="builder-item-name grow">{p.name}</span>
                    <span className="tiny muted">{KIND_LABEL[p.kind]}</span>
                  </button>
                </li>
              ))}
            </ul>
            {addable.length > SHOWN && <span className="tiny muted">{addable.length - SHOWN} more. Search to narrow the list.</span>}
          </div>
        )}
        {error && <div className="small text-err" role="alert">{error}</div>}
      </section>
      {part.components.length > 0 && <Totals part={part} />}
    </>
  );
}
