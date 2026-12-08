import { useCallback, useEffect, useState } from 'react';
import { getFileLinks, getFileLinkSuggestions, getFiles, setFileLinks, type FileLinks, type FileLinkSuggestion } from '../api/files';
import type { FileId } from '../api/ids';
import type { LibraryFile } from '../data/types';

const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? '' : 's'}`;
const REASON: Record<string, string> = { object: 'on the plate', filename: 'from the file name' };

/** BIZ-392: a pre-sliced file's links to the library models it prints (link / unlink, suggestions from its plate objects and
 *  name, any model by hand); on a model, the pre-sliced files that print it and the completed jobs that count for it. */
export function FileLinksCard({ file }: { file: Pick<LibraryFile, 'id' | 'kind'> }) {
  const presliced = file.kind === 'gcode' || file.kind === 'gcode_3mf';
  const [links, setLinks] = useState<FileLinks | null>(null);
  const [suggested, setSuggested] = useState<FileLinkSuggestion[]>([]);
  const [models, setModels] = useState<LibraryFile[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Suggestions are best effort: a failure to read the file's plates never hides the links themselves.
  const suggest = useCallback((id: FileId) => (presliced ? getFileLinkSuggestions(id).catch(() => []) : Promise.resolve([])), [presliced]);

  useEffect(() => {
    let live = true;
    setLinks(null);
    getFileLinks(file.id).then(l => live && setLinks(l))
      .catch(e => live && setError(e instanceof Error ? e.message : 'Could not load links'));
    void suggest(file.id).then(s => live && setSuggested(s));
    if (presliced) getFiles({ kind: 'models' }).then(m => live && setModels(m)).catch(() => {});
    return () => { live = false; };
  }, [file.id, presliced, suggest]);

  async function save(ids: number[]) {
    setBusy(true);
    setError(null);
    try {
      setLinks(await setFileLinks(file.id, ids));
      setSuggested(await suggest(file.id));
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not save links');
    } finally {
      setBusy(false);
    }
  }

  if (links === null) return error ? <div className="tiny" role="alert" style={{ color: 'var(--err)' }}>{error}</div> : null;
  if (!presliced && links.printed_by.length === 0) return null;

  const linked = links.prints.map(p => p.file_id);
  const addable = models.filter(m => !linked.includes(m.id));

  return (
    <div className="col gap-2" data-testid="file-links" style={{ marginTop: 12 }}>
      {presliced ? <>
        <div className="row between">
          <span className="small fw-500">Prints these models</span>
          <span className="tiny muted">{plural(links.completed_jobs, 'completed job')}</span>
        </div>
        {error && <div className="tiny" role="alert" style={{ color: 'var(--err)' }}>{error}</div>}
        {links.prints.length === 0 && <span className="tiny muted">Not linked to any library model yet.</span>}
        {links.prints.map(p => (
          <div key={p.file_id} className="row between">
            <span className="small">{p.filename}</span>
            <button className="btn ghost sm" disabled={busy} aria-label={`Unlink ${p.filename}`}
                    onClick={() => void save(linked.filter(id => id !== p.file_id))}>Unlink</button>
          </div>
        ))}
        {suggested.length > 0 && <div className="tiny muted" style={{ marginTop: 4 }}>Suggested</div>}
        {suggested.map(s => (
          <div key={s.file_id} className="row between">
            <span className="small">{s.filename} <span className="tiny muted">· {REASON[s.reason] ?? s.reason}</span></span>
            <button className="btn sm" disabled={busy} aria-label={`Link ${s.filename}`}
                    onClick={() => void save([...linked, s.file_id])}>Link</button>
          </div>
        ))}
        {addable.length > 0 && (
          <select className="select" aria-label="Link another model" value="" disabled={busy}
                  onChange={e => { const id = Number(e.target.value); if (id) void save([...linked, id]); }}>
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
          <div key={p.file_id} className="row between">
            <span className="small">{p.filename}</span>
            <span className="tiny muted">{plural(p.completed_jobs, 'completed job')}</span>
          </div>
        ))}
      </>}
    </div>
  );
}
