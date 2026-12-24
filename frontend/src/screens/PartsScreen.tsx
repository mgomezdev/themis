// The part library (/parts): every part, printed, purchased or assembled, with what makes it and where it is used.
import { useState } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import { Icons } from '../components/icons';
import { Empty, ListState, LoadError } from '../components/ui';
import { createPart, useParts, type PartKind } from '../api/parts';
import { fmtMoney } from '../data/helpers';
import { KIND_LABEL, matchesPart, partSummary, plural } from '../lib/partLibrary';

const KINDS = Object.keys(KIND_LABEL) as PartKind[];
const KIND_HELP: Record<PartKind, string> = {
  printed: 'Made from a file in the library. You can link the file now, later or never.',
  purchased: 'Bought in, like screws or magnets.',
  assembly: 'Made of other parts.',
};

function NewPartForm({ onDone, onCreated }: { onDone: () => void; onCreated: (id: number) => void }) {
  const [name, setName] = useState('');
  const [kind, setKind] = useState<PartKind>('printed');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  async function submit() {
    setBusy(true);
    setError(null);
    try {
      onCreated((await createPart({ name: name.trim(), kind })).id);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setBusy(false);
    }
  }
  return (
    <form className="card col gap-3 part-form" aria-label="New part" onSubmit={e => { e.preventDefault(); void submit(); }}>
      <div className="row gap-3 wrap part-fields">
        <label className="col gap-1 small grow">Name
          <input className="input" type="text" autoFocus maxLength={255} value={name} placeholder="e.g. Left bracket" onChange={e => setName(e.target.value)} />
        </label>
        <label className="col gap-1 small">Kind
          <select className="select" value={kind} onChange={e => setKind(e.target.value as PartKind)}>
            {KINDS.map(k => <option key={k} value={k}>{KIND_LABEL[k]}</option>)}
          </select>
        </label>
      </div>
      <span className="small muted">{KIND_HELP[kind]}</span>
      {error && <div className="small text-err" role="alert">{error}</div>}
      <div className="row gap-2">
        <button className="btn sm" type="submit" disabled={busy || !name.trim()}>Add part</button>
        <button className="btn ghost sm" type="button" onClick={onDone}>Cancel</button>
      </div>
    </form>
  );
}

export function PartsScreen() {
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  const { parts, status, error, refetch } = useParts();
  const [search, setSearch] = useState('');
  const [kind, setKind] = useState<PartKind | 'all'>('all');
  const shown = parts.filter(p => (kind === 'all' || p.kind === kind) && matchesPart(p, search));
  return (
    <div className="col gap-3 parts-screen">
      {params.get('new') === '1' && (
        <NewPartForm onDone={() => setParams({}, { replace: true })} onCreated={id => void navigate(`/parts/${id}`, { replace: true })} />
      )}
      <div className="row gap-2 wrap">
        <input className="input parts-search" placeholder="Search name, part number, supplier…" aria-label="Search parts" value={search} onChange={e => setSearch(e.target.value)} />
        <div className="row gap-1 wrap" role="group" aria-label="Kind">
          {(['all', ...KINDS] as const).map(k => (
            <button key={k} className={`btn sm${kind === k ? '' : ' ghost'}`} aria-pressed={kind === k} onClick={() => setKind(k)}>
              {k === 'all' ? 'All' : KIND_LABEL[k]}
            </button>
          ))}
        </div>
      </div>
      {status === 'error' && <LoadError what="the part library" error={error} onRetry={refetch} />}
      {parts.length === 0 ? (
        <ListState status={status} what="parts" empty={
          <Empty icon={Icons.cube} title="No parts yet" sub="Add one here, or name the part in a file's details." />} />
      ) : shown.length === 0 ? (
        <div className="muted small list-loading">No matching parts</div>
      ) : (
        <div className="card file-list">
          <table className="tbl">
            <thead>
              <tr>
                <th>Part</th><th>Kind</th><th className="file-list-part">Made from</th>
                <th className="file-list-wide">Used in</th><th className="file-list-wide text-right">Cost each</th>
              </tr>
            </thead>
            <tbody>
              {shown.map(p => {
                const waiting = p.kind !== 'purchased' && p.files.length === 0 && p.components.length === 0;
                return (
                  <tr key={p.id} onClick={() => void navigate(`/parts/${p.id}`)}>
                    <td className="file-list-name">
                      <Link className="file-list-open" to={`/parts/${p.id}`} onClick={e => e.stopPropagation()}>{p.name}</Link>
                      <div className="tiny muted file-list-narrow">{partSummary(p)}</div>
                    </td>
                    <td className="small">{KIND_LABEL[p.kind]}</td>
                    <td className="file-list-part small builder-item-name">{waiting ? <span className="muted">{partSummary(p)}</span> : partSummary(p)}</td>
                    <td className="file-list-wide small">{p.used_in.map(a => a.name).join(', ') || <span className="muted">—</span>}</td>
                    <td className="file-list-wide small text-right nowrap">{p.unit_cost != null ? fmtMoney(p.unit_cost) : <span className="muted">—</span>}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      {parts.length > 0 && <span className="tiny muted">{plural(parts.length, 'part')}</span>}
    </div>
  );
}
