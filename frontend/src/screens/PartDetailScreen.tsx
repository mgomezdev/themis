// One part of the library (/parts/:id): its details, the files that make it or the parts it is made of, and where it is used.
import { useEffect, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import { ConfirmButton, ListState, LoadError } from '../components/ui';
import { useTopbarOverride } from '../components/topbarOverride';
import { PartContentsEditor } from '../components/parts/PartContentsEditor';
import { PartFilesEditor } from '../components/parts/PartFilesEditor';
import { asPartId, type PartId } from '../api/ids';
import { deletePart, getPart, updatePart, type Part, type PartKind } from '../api/parts';
import { useResource } from '../api/resource';
import { KIND_LABEL } from '../lib/partLibrary';

const fieldsOf = (p: Part) => ({
  name: p.name, kind: p.kind, part_number: p.part_number ?? '', supplier: p.supplier ?? '', url: p.url ?? '',
  unit_cost: p.unit_cost != null ? String(p.unit_cost) : '', notes: p.notes ?? '',
});
type Fields = ReturnType<typeof fieldsOf>;

function PartFieldsCard({ part, onChange }: { part: Part; onChange: (part: Part) => void }) {
  const [fields, setFields] = useState<Fields>(() => fieldsOf(part));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const dirty = JSON.stringify(fields) !== JSON.stringify(fieldsOf(part));
  const set = (patch: Partial<Fields>) => { setError(null); setFields({ ...fields, ...patch }); };
  const purchased = fields.kind === 'purchased';

  async function save() {
    const cost = fields.unit_cost.trim() ? Number(fields.unit_cost) : null;
    if (cost !== null && !Number.isFinite(cost)) { setError('The cost must be a number'); return; }
    setBusy(true);
    setError(null);
    try {
      const saved = await updatePart(part.id, {
        name: fields.name, kind: fields.kind, part_number: fields.part_number || null, supplier: fields.supplier || null,
        url: fields.url || null, unit_cost: cost, notes: fields.notes || null,
      });
      setFields(fieldsOf(saved));
      onChange(saved);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }
  const text = (key: 'name' | 'part_number' | 'supplier' | 'url', label: string, max: number) => (
    <label className="col gap-1 small grow">{label}
      <input className="input" type={key === 'url' ? 'url' : 'text'} maxLength={max} value={fields[key]} onChange={e => set({ [key]: e.target.value })} />
    </label>
  );
  return (
    <form className="card col gap-3 part-card" aria-label="Details" noValidate onSubmit={e => { e.preventDefault(); void save(); }}>
      <div className="row gap-3 wrap part-fields">
        {text('name', 'Name', 255)}
        <label className="col gap-1 small">Kind
          <select className="select" value={fields.kind} onChange={e => set({ kind: e.target.value as PartKind })}>
            {(Object.keys(KIND_LABEL) as PartKind[]).map(k => <option key={k} value={k}>{KIND_LABEL[k]}</option>)}
          </select>
        </label>
        {text('part_number', 'Part number', 120)}
      </div>
      {purchased && (
        <div className="row gap-3 wrap part-fields">
          {text('supplier', 'Supplier', 255)}
          {text('url', 'Link to buy it', 2000)}
          <label className="col gap-1 small">Cost each
            <input className="input" type="number" min={0} step="0.01" value={fields.unit_cost} onChange={e => set({ unit_cost: e.target.value })} />
          </label>
        </div>
      )}
      {purchased && part.url && <a className="small part-link-to builder-item-name" href={part.url} target="_blank" rel="noreferrer">Open the shop page</a>}
      <label className="col gap-1 small">Notes
        <textarea className="textarea" maxLength={10000} value={fields.notes} onChange={e => set({ notes: e.target.value })} />
      </label>
      {error && <div className="small text-err" role="alert">{error}</div>}
      {dirty && (
        <div className="row gap-2">
          <button className="btn primary sm" type="submit" disabled={busy || !fields.name.trim()}>Save</button>
          <button className="btn ghost sm" type="button" disabled={busy} onClick={() => { setError(null); setFields(fieldsOf(part)); }}>Discard</button>
        </div>
      )}
    </form>
  );
}

function PartDetail({ id }: { id: PartId }) {
  const navigate = useNavigate();
  const { data: part, setData, status, error, refetch } = useResource<Part | null>(() => getPart(id), null, [id]);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  useTopbarOverride(part?.name, part ? ['Workshop', { label: 'Parts', to: '/parts' }] : undefined);
  useEffect(() => setDeleteError(null), [part]);

  if (!part) {
    return status === 'error' ? <LoadError what="this part" error={error} onRetry={refetch} /> : <ListState status={status} what="the part" empty={null} />;
  }
  async function remove() {
    setDeleteError(null);
    try {
      await deletePart(id);
      void navigate('/parts');
    } catch (e) {
      setDeleteError(e instanceof Error ? e.message : String(e));
    }
  }
  return (
    <div className="col gap-3 parts-screen">
      <PartFieldsCard part={part} onChange={setData} />
      {part.kind === 'printed' && <PartFilesEditor part={part} onChange={setData} />}
      {part.kind === 'assembly' && <PartContentsEditor part={part} onChange={setData} />}
      <section className="card col gap-3 part-card" aria-label="Used in">
        <h2 className="jd-card-title jd-flush">Used in</h2>
        {part.used_in.length === 0 ? <span className="small muted">No assembly uses it.</span> : (
          <ul className="part-lines">
            {part.used_in.map(a => <li key={a.id} className="part-line"><Link className="builder-item-name part-link-to" to={`/parts/${a.id}`}>{a.name}</Link></li>)}
          </ul>
        )}
      </section>
      <div className="col gap-2">
        <div><ConfirmButton className="btn ghost sm text-err" onConfirm={() => void remove()}
               prompt={`Delete the part “${part.name}”?${part.files.length ? ' Its files stay in the library.' : ''}`}>Delete part</ConfirmButton></div>
        {deleteError && <div className="small text-err" role="alert">{deleteError}</div>}
      </div>
    </div>
  );
}

export function PartDetailScreen() {
  const id = Number(useParams<{ id: string }>().id);
  return <PartDetail key={id} id={asPartId(id)} />;
}
