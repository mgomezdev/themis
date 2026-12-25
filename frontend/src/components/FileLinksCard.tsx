import { useCallback, useEffect, useState } from 'react';
import { getFileLinks, getFileLinkSuggestions, getFiles, getModelObjects, setFileLinks, type FileLinks, type FileLinkSuggestion,
  type FileLinkTarget, type ModelObject } from '../api/files';
import type { FileId } from '../api/ids';
import type { LibraryFile } from '../data/types';

const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? '' : 's'}`;
const REASON: Record<string, string> = { object: 'on the plate', filename: 'from the file name' };
const is3mfModel = (name: string) => /\.3mf$/i.test(name) && !/\.gcode\.3mf$/i.test(name);
type Picking = { file_id: number; filename: string; plates: number };

/** BIZ-392: a pre-sliced file's links to the library models it prints (link / unlink, suggestions from its plate objects and
 *  name, any model by hand); on a model, the pre-sliced files that print it and the completed jobs that count for it.
 *  An STL is linked whole; a 3MF link names the plate or object of it that the file prints (asked for when linking). */
export function FileLinksCard({ file }: { file: Pick<LibraryFile, 'id' | 'kind'> }) {
  const presliced = file.kind === 'gcode' || file.kind === 'gcode_3mf';
  const [links, setLinks] = useState<FileLinks | null>(null);
  const [suggested, setSuggested] = useState<FileLinkSuggestion[]>([]);
  const [models, setModels] = useState<LibraryFile[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [picking, setPicking] = useState<Picking | null>(null);
  const [objects, setObjects] = useState<ModelObject[] | null>(null);
  const [part, setPart] = useState('p:1');

  // Suggestions are best effort: a failure to read the file's plates never hides the links themselves.
  const suggest = useCallback((id: FileId) => (presliced ? getFileLinkSuggestions(id).catch(() => []) : Promise.resolve([])), [presliced]);

  useEffect(() => {
    let live = true;
    setLinks(null);
    getFileLinks(file.id).then(l => live && setLinks(l))
      .catch(e => live && setError(e instanceof Error ? e.message : 'Could not load links'));
    void suggest(file.id).then(s => live && setSuggested(s));
    if (presliced) getFiles({ kind: 'models' }).then(m => live && setModels(m.filter(f => !f.missing))).catch(() => {});
    return () => { live = false; };
  }, [file.id, presliced, suggest]);

  useEffect(() => {
    if (!picking) return;
    let live = true;
    setObjects(null);
    getModelObjects(picking.file_id as FileId).then(o => live && setObjects(o)).catch(() => live && setObjects([]));
    return () => { live = false; };
  }, [picking]);

  async function save(targets: FileLinkTarget[]) {
    setBusy(true);
    setError(null);
    try {
      setLinks(await setFileLinks(file.id, targets));
      setPicking(null);
      setSuggested(await suggest(file.id));
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not save links');
    } finally {
      setBusy(false);
    }
  }

  if (links === null) return error ? <div className="tiny" role="alert" style={{ color: 'var(--err)' }}>{error}</div> : null;
  if (!presliced && links.printed_by.length === 0) return null;

  // The links as they stand, sent back whole with each change (a legacy whole-file 3MF link is kept only while re-sent as is).
  const current: FileLinkTarget[] = links.prints.map(p => ({
    model_file_id: p.file_id, target_kind: p.target_kind, target_ref: p.target_ref,
  }));
  const wholeLinked = links.prints.filter(p => p.target_kind === 'file').map(p => p.file_id);
  const addable = models.filter(m => m.kind === '3mf' || !wholeLinked.includes(m.id));
  // A 3MF asks which plate or object it is before it is linked; anything else links whole at once.
  const link = (id: number, filename: string, needsPart: boolean) => {
    if (!needsPart) return void save([...current, { model_file_id: id }]);
    setPart('p:1');
    setPicking({ file_id: id, filename, plates: models.find(m => m.id === id)?.plate_count ?? 1 });
  };
  const linkPart = (p: Picking) => void save([...current, part.startsWith('o:')
    ? { model_file_id: p.file_id, target_kind: '3mf_object', target_ref: part.slice(2) }
    : { model_file_id: p.file_id, target_kind: '3mf_plate', target_ref: part.slice(2) }]);
  const named = (p: { filename: string; target_label: string | null }) => p.target_label ? `${p.filename} · ${p.target_label}` : p.filename;

  return (
    <div className="col gap-2" data-testid="file-links" style={{ marginTop: 12 }}>
      {presliced ? <>
        <div className="row between">
          <span className="small fw-500">Prints these models</span>
          <span className="tiny muted">{plural(links.completed_jobs, 'completed job')}</span>
        </div>
        {error && <div className="tiny" role="alert" style={{ color: 'var(--err)' }}>{error}</div>}
        {links.prints.length === 0 && <span className="tiny muted">Not linked to any library model yet.</span>}
        {links.prints.map((p, i) => (
          <div key={`${p.file_id}:${p.target_kind}:${p.target_ref ?? ''}`} className="row between">
            <span className="small">{named(p)}
              {p.target_kind === 'file' && is3mfModel(p.filename) && (
                <span className="tiny" style={{ color: 'var(--warn)' }}> · whole file: unlink and link it again to name a plate or object</span>
              )}
            </span>
            <button className="btn ghost sm" disabled={busy} aria-label={`Unlink ${named(p)}`}
                    onClick={() => void save(current.filter((_, j) => j !== i))}>Unlink</button>
          </div>
        ))}
        {picking && (
          <div className="row gap-1" style={{ flexWrap: 'wrap' }} data-testid="link-part">
            <span className="small">Which part of {picking.filename}?</span>
            <select className="select" aria-label={`Part of ${picking.filename}`} value={part} disabled={busy}
                    onChange={e => setPart(e.target.value)} style={{ maxWidth: 220, fontSize: 12 }}>
              {Array.from({ length: Math.max(1, picking.plates) }, (_, n) => (
                <option key={n} value={`p:${n + 1}`}>Plate {n + 1}</option>
              ))}
              {objects?.map(o => <option key={o.id} value={`o:${o.id}`}>Object: {o.name}</option>)}
            </select>
            <button className="btn sm" disabled={busy} onClick={() => linkPart(picking)}>Link part</button>
            <button className="btn ghost sm" disabled={busy} onClick={() => setPicking(null)}>Cancel</button>
          </div>
        )}
        {suggested.length > 0 && <div className="tiny muted" style={{ marginTop: 4 }}>Suggested</div>}
        {suggested.map(s => (
          <div key={s.file_id} className="row between">
            <span className="small">{s.filename} <span className="tiny muted">· {REASON[s.reason] ?? s.reason}</span></span>
            <button className="btn sm" disabled={busy} aria-label={`Link ${s.filename}`}
                    onClick={() => link(s.file_id, s.filename, s.needs_part)}>Link</button>
          </div>
        ))}
        {addable.length > 0 && (
          <select className="select" aria-label="Link another model" value="" disabled={busy}
                  onChange={e => {
                    const m = models.find(x => x.id === Number(e.target.value));
                    if (m) link(m.id, m.original_filename, m.kind === '3mf');
                  }}>
            <option value="">Link another model…</option>
            {addable.map(m => <option key={m.id} value={m.id}>{m.original_filename}</option>)}
          </select>
        )}
      </> : <>
        <div className="row between">
          <span className="small fw-500">Printed by</span>
          <span className="tiny muted" title="Every completed job of a linked file counts, whichever plate it ran">{plural(links.completed_jobs, 'completed job')} in all</span>
        </div>
        {links.printed_by.map(p => (
          <div key={`${p.file_id}:${p.target_kind}:${p.target_ref ?? ''}`} className="row between">
            <span className="small">{named(p)}{p.removed && <span className="tiny muted"> (file deleted)</span>}</span>
            <span className="tiny muted">{plural(p.completed_jobs, 'completed job')}</span>
          </div>
        ))}
      </>}
    </div>
  );
}
