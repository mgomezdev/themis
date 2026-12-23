import { useEffect, useId, useState } from 'react';
import { Link } from 'react-router-dom';
import { getFileParts, getModelObjects, getPartNames, setFileParts, type FilePart } from '../api/files';
import type { PartId } from '../api/ids';
import { getPart, updatePart } from '../api/parts';
import type { LibraryFile } from '../data/types';
import { freeTargets, groupParts, groupsProblem, partsToSave, renamedParts, targetKey, WHOLE_FILE, type PartGroup, type PartTarget, type Renamed } from '../screens/files/partGroups';
import { Icons } from './icons';

type LibraryPart = { id: PartId; name: string };
const inLibrary = (parts: readonly FilePart[]): LibraryPart[] => [...new Map(parts.map(p => [p.part_id, { id: p.part_id, name: p.name }])).values()];

const errorText = (e: unknown, fallback: string) => (e instanceof Error ? e.message : fallback);

/** The part names of a library file. An STL (or sliced file) is one part; a 3MF can hold several, each made of the plates or
 *  objects picked for it, so STLs merged into one 3MF can still be one part. The names are parts of the part library: a new
 *  name adds one there, and a part that loses its last file stays there. */
export function FilePartsCard({ file, onSaved }: { file: Pick<LibraryFile, 'id' | 'kind' | 'plate_count'>; onSaved?: () => void }) {
  const is3mf = file.kind === '3mf';
  const namesId = useId();
  const [groups, setGroups] = useState<PartGroup[] | null>(null);
  const [before, setBefore] = useState<PartGroup[]>([]);
  const [names, setNames] = useState<string[]>([]);
  const [objects, setObjects] = useState<PartTarget[]>([]);
  const [objectsError, setObjectsError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [retry, setRetry] = useState(0);
  const [library, setLibrary] = useState<LibraryPart[]>([]);
  const [fileless, setFileless] = useState<LibraryPart[]>([]);
  /** A new name on what was another part: renamed, or a different part? */
  const [asked, setAsked] = useState<{ about: Renamed; answers: ReadonlyMap<string, boolean> } | null>(null);

  useEffect(() => {
    let live = true;
    setError(null);
    setFileless([]);
    setAsked(null);
    getFileParts(file.id).then(p => {
      if (!live) return;
      setLibrary(inLibrary(p));
      const g = groupParts(p);
      setGroups(g);
      setBefore(g);
    }).catch(e => live && setError(errorText(e, 'Could not load the part names')));
    // Both only help choosing: without them names can still be typed and plates still be picked.
    getPartNames().then(n => live && setNames(n)).catch(() => {});
    if (is3mf) {
      getModelObjects(file.id).then(o => live && setObjects(o.map(x => ({ kind: '3mf_object', ref: x.id, label: x.name || `Object ${x.id}` }))))
        .catch(e => live && setObjectsError(errorText(e, 'unknown error')));
    }
    return () => { live = false; };
  }, [file.id, is3mf, retry]);

  if (groups === null) {
    return error ? <div className="tiny text-err file-parts" role="alert">{error}{' '}
      <button className="btn ghost sm" onClick={() => setRetry(n => n + 1)}>Retry</button></div> : null;
  }

  const change = (i: number, patch: Partial<PartGroup>) => {
    setError(null);
    setAsked(null);
    setGroups(groups.map((g, j) => (j === i ? { ...g, ...patch } : g)));
  };
  const dirty = JSON.stringify(partsToSave(groups)) !== JSON.stringify(partsToSave(before)) || groupsProblem(groups) !== null;
  const plates: PartTarget[] = is3mf
    ? Array.from({ length: Math.max(1, file.plate_count) }, (_, n) => ({ kind: '3mf_plate', ref: String(n + 1), label: `Plate ${n + 1}` })) : [];
  const free = freeTargets([WHOLE_FILE, ...plates, ...objects], groups);

  /** `answers`: old name -> true when the part was renamed, false when the new name is a part of its own. */
  async function save(next: PartGroup[], answers: ReadonlyMap<string, boolean> = new Map()) {
    const problem = groupsProblem(next);
    if (problem) { setError(problem); return; }
    const renamed = renamedParts(before, next, names);
    const open = renamed.find(r => !r.respelled && !answers.has(r.from));
    if (open) { setError(null); setAsked({ about: open, answers }); return; }
    setAsked(null);
    setBusy(true);
    setError(null);
    try {
      for (const r of renamed) {
        const part = library.find(p => p.name === r.from);
        if (part && (r.respelled || answers.get(r.from))) await updatePart(part.id, { name: r.to });
      }
      const parts = await setFileParts(file.id, partsToSave(next));
      const g = groupParts(parts);
      const now = inLibrary(parts);
      const gone = library.filter(p => !now.some(n => n.id === p.id));
      setLibrary(now);
      // Best effort: only says what became of the part, the save itself is done.
      void Promise.all(gone.map(p => getPart(p.id).then(x => (x.files.length === 0 ? p : null), () => null)))
        .then(left => setFileless(left.filter(p => p !== null)));
      setGroups(g);
      setBefore(g);
      onSaved?.();
      getPartNames().then(setNames).catch(() => {});
    } catch (e) {
      setError(errorText(e, 'Could not save the part names'));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="col gap-2 file-parts" data-testid="file-parts" onSubmit={e => { e.preventDefault(); void save(groups); }}>
      <span className="tag-key">{is3mf ? 'Parts in this file' : 'Part'}</span>
      <datalist id={namesId}>{names.map(n => <option key={n} value={n} />)}</datalist>
      {groups.map((g, i) => (
        <div key={i} className="col gap-1 file-part">
          <div className="row gap-1">
            <input className="input grow min-0" type="text" list={namesId} maxLength={255} value={g.name} disabled={busy}
                   aria-label={groups.length > 1 ? `Part ${i + 1} name` : 'Part name'}
                   placeholder="Part name, e.g. Left bracket" onChange={e => change(i, { name: e.target.value })} />
            {groups.length > 1 && (
              <button type="button" className="btn ghost icon sm" disabled={busy} title="Remove this part"
                      aria-label={`Remove ${g.name.trim() || `part ${i + 1}`}`}
                      onClick={() => { setError(null); setAsked(null); setGroups(groups.filter((_, j) => j !== i)); }}>{Icons.x}</button>
            )}
          </div>
          {is3mf && (
            <div className="row gap-1 wrap">
              {g.targets.map(t => (
                <button key={targetKey(t)} type="button" className="btn ghost sm" disabled={busy} aria-label={`Remove ${t.label}`}
                        onClick={() => change(i, { targets: g.targets.filter(x => targetKey(x) !== targetKey(t)) })}>
                  {t.label} {Icons.x}
                </button>
              ))}
              {free.length > 0 && (
                <select className="select file-part-add" value="" disabled={busy}
                        aria-label={g.name.trim() ? `Add a plate or object to ${g.name.trim()}` : `Add a plate or object to part ${i + 1}`}
                        onChange={e => {
                          const t = free.find(x => targetKey(x) === e.target.value);
                          // naming a plate or object replaces "the whole file is this part"
                          if (t) change(i, { targets: t.kind === 'file' ? [t] : [...g.targets.filter(x => x.kind !== 'file'), t] });
                        }}>
                  <option value="">Made of…</option>
                  {free.map(t => <option key={targetKey(t)} value={targetKey(t)}>{t.kind === '3mf_object' ? `Object: ${t.label}` : t.label}</option>)}
                </select>
              )}
            </div>
          )}
        </div>
      ))}
      {library.length > 0 && (
        <span className="tiny muted">In the part library: {library.map((p, i) => (
          <span key={p.id}>{i > 0 && ', '}<Link className="part-link-to" to={`/parts/${p.id}`}>{p.name}</Link></span>))}</span>
      )}
      {fileless.map(p => (
        <span key={p.id} className="tiny muted" role="status">
          <Link className="part-link-to" to={`/parts/${p.id}`}>{p.name}</Link> stays in the part library, without a file.</span>
      ))}
      {error && <div className="tiny text-err" role="alert">{error}</div>}
      {asked && (
        <div className="col gap-1 small" role="group" aria-label="New name">
          <span>Is “{asked.about.to}” the new name of “{asked.about.from}”, or a different part?</span>
          <div className="row gap-2 wrap">
            <button type="button" className="btn sm" autoFocus
                    onClick={() => void save(groups, new Map(asked.answers).set(asked.about.from, true))}>Rename the part</button>
            <button type="button" className="btn ghost sm"
                    onClick={() => void save(groups, new Map(asked.answers).set(asked.about.from, false))}>Add a new part</button>
          </div>
          <span className="tiny muted">A rename shows everywhere “{asked.about.from}” is used. A new part leaves “{asked.about.from}” without this file.</span>
        </div>
      )}
      {(is3mf || dirty) && !asked && (
        <div className="row gap-2">
          {dirty && <button className="btn sm" type="submit" disabled={busy}>Save {is3mf ? 'parts' : 'part name'}</button>}
          {is3mf && <button className="btn ghost sm" type="button" disabled={busy}
                            onClick={() => setGroups([...groups, { name: '', targets: [] }])}>{Icons.plus} Another part</button>}
        </div>
      )}
      {is3mf && (objectsError
        ? <span className="tiny muted">Only plates can be picked: the objects in this file could not be read ({objectsError}).</span>
        : <span className="tiny muted">Objects that were merged from several files can be one part: add each to it.</span>)}
    </form>
  );
}
