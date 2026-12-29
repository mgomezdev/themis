// The Builder's part picker (Items tab, left): the part library by name, single parts or assemblies. Choosing a part adds
// what prints it, choosing an assembly adds everything in it.
import { useState } from 'react';
import { ListState, LoadError } from '../ui';
import { useParts } from '../../api/parts';
import { KIND_LABEL, matchesPart, partSummary } from '../../lib/partLibrary';
import { PartFileChooser } from './PartFileChooser';
import type { useAddPart } from './useAddPart';

const WORDS = {
  parts: { title: 'Part library', what: 'parts', none: 'No parts yet. Add them under Parts, or name them in a file’s details.' },
  assemblies: { title: 'Assemblies', what: 'assemblies', none: 'No assemblies yet. Add one under Parts: choose New part, then the kind Assembly.' },
} as const;

export function PartPicker({ show, adding }: { show: keyof typeof WORDS; adding: ReturnType<typeof useAddPart> }) {
  const { parts, status, error, refetch } = useParts();
  const [search, setSearch] = useState('');
  const [quantity, setQuantity] = useState('1');
  const [ask, setAsk] = useState(false);
  const count = Math.max(1, parseInt(quantity) || 1);
  if (adding.pending) return <PartFileChooser contents={adding.pending} onPick={adding.pick} onCancel={adding.cancel} />;
  const { title, what, none } = WORDS[show];
  const offered = parts.filter(p => (p.kind === 'assembly') === (show === 'assemblies'));
  const shown = offered.filter(p => matchesPart(p, search));
  return (
    <div className="card col gap-2 part-picker">
      <span className="tag-key">{title}</span>
      <div className="row gap-2">
        <input className="input grow min-0" placeholder={`Search ${what}…`} aria-label={`Search ${what}`} value={search} onChange={e => setSearch(e.target.value)} />
        <label className="row gap-1 small">Qty
          <input className="input part-qty" type="number" min={1} value={quantity} aria-label="How many to add" onChange={e => setQuantity(e.target.value)} />
        </label>
      </div>
      <label className="row gap-2 small part-choice-file">
        <input type="checkbox" checked={ask} onChange={e => setAsk(e.target.checked)} />
        Let me choose files, even with a default
      </label>
      {status === 'error' && <LoadError what="the part library" error={error} onRetry={refetch} />}
      {shown.length === 0 && (
        <ListState status={status} what={what} empty={
          <span className="small muted">{offered.length ? `No matching ${what}` : none}</span>} />
      )}
      <ul className="part-picker-list" aria-label={title}>
        {shown.map(p => (
          <li key={p.id}>
            <button className="part-row" disabled={adding.busy} title={`Add ${p.name}`}
                    onClick={() => void adding.start({ partId: p.id, quantity: count, ask })}>
              <span className="col min-0 grow">
                <span className="fw-500 builder-item-name">{p.name}</span>
                <span className="tiny muted builder-item-name">{partSummary(p)}</span>
              </span>
              <span className="tiny muted">{KIND_LABEL[p.kind]}</span>
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}
