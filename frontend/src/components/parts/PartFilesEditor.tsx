// The files that make a printed part: link and unlink them, say which plates or objects of a 3MF it is, pick the default.
import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { getModelObjects, useFiles } from '../../api/files';
import type { FileId } from '../../api/ids';
import { setPartFiles, updatePart, type Part, type PartFileTarget } from '../../api/parts';
import type { LibraryFile } from '../../data/types';
import { fileLabel } from '../../lib/partLibrary';
import { isPickableModel } from '../../lib/stlTree';
import { targetKey, WHOLE_FILE, type PartTarget } from '../../screens/files/partGroups';
import { Icons } from '../icons';
import { LoadError } from '../ui';

const SHOWN = 30;

/** Link one file: any model whole, or for a 3MF the plates and objects that together are this part. */
function LinkFile({ part, onLink, onCancel, busy }: {
  part: Part; onLink: (targets: PartFileTarget[]) => void; onCancel: () => void; busy: boolean;
}) {
  const { files, status, error, refetch } = useFiles({});
  const [search, setSearch] = useState('');
  const [file, setFile] = useState<LibraryFile | null>(null);
  const [objects, setObjects] = useState<PartTarget[] | null>(null);
  const [unread, setUnread] = useState<string | null>(null);
  const [picked, setPicked] = useState<PartTarget[]>([]);

  useEffect(() => {
    if (!file) return;
    let live = true;
    setObjects(null);
    setUnread(null);
    getModelObjects(file.id)
      .then(o => live && setObjects(o.map(x => ({ kind: '3mf_object', ref: x.id, label: x.name || `Object ${x.id}` }))))
      .catch(e => { if (live) { setObjects([]); setUnread(e instanceof Error ? e.message : String(e)); } });
    return () => { live = false; };
  }, [file]);

  const linked = new Map(part.files.map(f => [f.file_id, f.targets]));
  const q = search.trim().toLowerCase();
  const found = files.filter(f => isPickableModel(f) && (f.kind === '3mf' || !linked.has(f.id)) && (!q || f.original_filename.toLowerCase().includes(q)));
  const choose = (f: LibraryFile) => {
    if (f.kind === '3mf') {                                      // one that is linked already opens with what it has, to add or take out
      setPicked((linked.get(f.id) ?? []).map(t => ({ kind: t.target_kind, ref: t.target_ref, label: t.target_label ?? WHOLE_FILE.label })));
      setFile(f);
    } else onLink([{ file_id: f.id, target_kind: 'file', target_ref: null }]);
  };

  if (file) {
    const plates = Array.from({ length: Math.max(1, file.plate_count) }, (_, i): PartTarget => ({ kind: '3mf_plate', ref: String(i + 1), label: `Plate ${i + 1}` }));
    const toggle = (t: PartTarget) => {
      const on = picked.some(p => targetKey(p) === targetKey(t));
      // the whole file, its plates and its objects exclude each other: the file holds its plates, a plate its objects
      setPicked(on ? picked.filter(p => targetKey(p) !== targetKey(t)) : t.kind === 'file' ? [t] : [...picked.filter(p => p.kind === t.kind), t]);
    };
    return (
      <div className="col gap-2 part-link" role="group" aria-label={`What of ${file.original_filename}`}>
        <span className="small">What of <strong className="builder-item-name">{file.original_filename}</strong> is this part? Several plates or several objects can be one part.</span>
        {[WHOLE_FILE, ...plates, ...(objects ?? [])].map(t => (
          <label key={targetKey(t)} className="row gap-2 small part-choice-file">
            <input type="checkbox" checked={picked.some(p => targetKey(p) === targetKey(t))} onChange={() => toggle(t)} />
            {t.kind === '3mf_object' ? `Object: ${t.label}` : t.label}
          </label>
        ))}
        {objects === null && <span className="tiny muted">Reading the objects in it…</span>}
        {unread !== null && <span className="tiny muted">Only plates can be picked: the objects in this file could not be read ({unread}).</span>}
        <div className="row gap-2 wrap">
          <button className="btn sm" disabled={busy || picked.length === 0}
                  onClick={() => onLink(picked.map(t => ({ file_id: file.id, target_kind: t.kind, target_ref: t.ref })))}>{linked.has(file.id) ? 'Save' : 'Link file'}</button>
          <button className="btn ghost sm" onClick={() => setFile(null)}>Back to files</button>
        </div>
      </div>
    );
  }
  return (
    <div className="col gap-2 part-link">
      <div className="row gap-2">
        <input className="input grow min-0" autoFocus placeholder="Search files…" aria-label="Search files" value={search} onChange={e => setSearch(e.target.value)} />
        <button className="btn ghost sm" onClick={onCancel}>Cancel</button>
      </div>
      {status === 'error' && <LoadError what="the files" error={error} onRetry={refetch} />}
      {status === 'ready' && found.length === 0 && <span className="small muted">{q ? 'No matching files' : 'No other files in the library'}</span>}
      <ul className="part-picker-list" aria-label="Files to link">
        {found.slice(0, SHOWN).map(f => (
          <li key={f.id}>
            <button className="part-row" disabled={busy} title={`Link ${f.original_filename}`} onClick={() => choose(f)}>
              <span className="col min-0 grow">
                <span className="builder-item-name">{f.original_filename}</span>
                <span className="tiny muted builder-item-name">{f.folder || '/'}{linked.has(f.id) ? ' · linked, change what of it' : f.part_names.length ? ` · part: ${f.part_names.join(', ')}` : ''}</span>
              </span>
            </button>
          </li>
        ))}
      </ul>
      {found.length > SHOWN && <span className="tiny muted">{found.length - SHOWN} more. Search to narrow the list.</span>}
    </div>
  );
}

export function PartFilesEditor({ part, onChange }: { part: Part; onChange: (part: Part) => void }) {
  const [linking, setLinking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function run(change: () => Promise<Part>): Promise<void> {
    setBusy(true);
    setError(null);
    try {
      onChange(await change());
      setLinking(false);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }
  const current: PartFileTarget[] = part.files.flatMap(f => f.targets.map(t => ({ file_id: f.file_id, target_kind: t.target_kind, target_ref: t.target_ref })));
  const link = (targets: PartFileTarget[]) => {
    const files = new Set(targets.map(t => t.file_id));
    void run(() => setPartFiles(part.id, [...current.filter(t => !files.has(t.file_id)), ...targets]));
  };
  const setDefault = (id: FileId | null) => void run(() => updatePart(part.id, { default_file_id: id }));
  const several = part.files.length > 1;

  return (
    <section className="card col gap-3 part-card" aria-label="Files">
      <div className="row between gap-2">
        <h2 className="jd-card-title jd-flush">Files</h2>
        {!linking && <button className="btn sm" onClick={() => { setError(null); setLinking(true); }}>{Icons.link} Link a file</button>}
      </div>
      {part.files.length === 0 && !linking && (
        <span className="small muted">No file yet. That's fine: the part can be used in assemblies and projects, and printed once it has one.</span>
      )}
      {several && <span className="small muted">The default is used without asking when this part goes into a project. With none, you choose each time.</span>}
      {part.files.length > 0 && (
        <ul className="part-lines" role={several ? 'radiogroup' : undefined} aria-label={several ? 'Default file' : undefined}>
          {part.files.map(f => (
            <li key={f.file_id} className="row gap-3 part-line">
              {several && (
                <label className="file-list-hit" title="Use by default">
                  <input type="radio" name="default-file" aria-label={`Use ${f.filename} by default`} checked={f.is_default} disabled={busy}
                         onChange={() => setDefault(f.file_id)} />
                </label>
              )}
              <span className="col min-0 grow">
                <Link className="builder-item-name part-link-to" to={`/files?file=${f.file_id}`}>{fileLabel(f)}</Link>
                <span className="tiny muted builder-item-name">{f.folder || '/'}{several && f.is_default ? ' · default' : ''}</span>
                {f.missing && <span className="tiny text-err">Lost: not on the disk</span>}
              </span>
              <button className="btn ghost sm" disabled={busy} aria-label={`Unlink ${f.filename}`}
                      onClick={() => void run(() => setPartFiles(part.id, current.filter(t => t.file_id !== f.file_id)))}>Unlink</button>
            </li>
          ))}
        </ul>
      )}
      {several && part.default_file_id !== null && (
        <button className="btn ghost sm jd-back" disabled={busy} onClick={() => setDefault(null)}>No default, ask each time</button>
      )}
      {linking && <LinkFile part={part} busy={busy} onLink={link} onCancel={() => setLinking(false)} />}
      {error && <div className="small text-err" role="alert">{error}</div>}
    </section>
  );
}
