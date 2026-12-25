// Files: point a lost entry at the file it is now. The entry keeps its tags, links and job history.
import { useEffect, useState } from 'react';
import { Icons } from '../../components/icons';
import { LoadError } from '../../components/ui';
import { repairFile, uploadLibraryFile, useFiles, type FileSuggestion } from '../../api/files';
import type { FileId } from '../../api/ids';
import type { LibraryFile } from '../../data/types';
import { fmtBytes } from '../../data/helpers';
import { useDialogFocus } from '../../lib/dialogFocus';

const SHOWN = 30;
const ACCEPT: Record<string, string> = { stl: '.stl', '3mf': '.3mf', gcode: '.gcode', gcode_3mf: '.gcode.3mf,.3mf' };

/** A library file to repair with. */
interface Choice { id: FileId; filename: string; folder: string; size_bytes: number; note?: string; /** the same content, not just the name */ sure?: boolean }

function ChoiceRows({ label, choices, picked, busy, onPick }: {
  label: string; choices: Choice[]; picked: FileId | null; busy: boolean; onPick: (c: Choice) => void;
}) {
  return (
    <ul className="part-picker-list" aria-label={label}>
      {choices.map(c => (
        <li key={c.id}>
          <button className="part-row" disabled={busy} aria-pressed={c.id === picked} onClick={() => onPick(c)}>
            <span className="col min-0 grow">
              <span className="builder-item-name">{c.filename}</span>
              <span className="tiny muted builder-item-name">{c.folder || '/'} · {fmtBytes(c.size_bytes)}</span>
            </span>
            {c.note && <span className={`pill ${c.sure ? 'ok' : 'idle'}`}>{c.note}</span>}
          </button>
        </li>
      ))}
    </ul>
  );
}

export function RepairDialog({ file, suggestions, onRepaired, onClose }: {
  file: LibraryFile; suggestions: FileSuggestion[]; onRepaired: (now: LibraryFile) => void; onClose: () => void;
}) {
  const { files, status, error: loadError, refetch } = useFiles({});
  const [search, setSearch] = useState('');
  const [picked, setPicked] = useState<Choice | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const body = useDialogFocus<HTMLDivElement>();

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape' && !busy) onClose(); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose, busy]);

  const suggested = suggestions.map((s): Choice => ({
    id: s.file_id, filename: s.filename, folder: s.folder, size_bytes: s.size_bytes, sure: s.reason === 'same_content',
    note: s.reason === 'same_content' ? 'Same content' : 'Same name',
  }));
  const q = search.trim().toLowerCase();
  const found = files.filter(f => f.kind === file.kind && !f.missing && f.id !== file.id && !suggested.some(s => s.id === f.id)
    && (!q || `${f.folder}/${f.original_filename}`.toLowerCase().includes(q)));

  async function run(work: () => Promise<LibraryFile>) {
    setBusy(true);
    setError(null);
    try { onRepaired(await work()); }
    catch (e) { setError(e instanceof Error ? e.message : String(e)); setBusy(false); refetch(); }
  }

  const upload = (f: File) => run(async () => {
    const up = await uploadLibraryFile(f, file.folder || '/');
    if (up.id === file.id) return up;                            // the upload already went to the entry: the same bytes, or the same name in its folder
    if (up.kind !== file.kind) throw new Error(`${up.original_filename} is in the library now, but it is another kind of file than ${file.original_filename}. Choose another file.`);
    try { return await repairFile(file.id, up.id); }
    catch (e) { throw new Error(`${up.original_filename} is in the library now, but the repair failed: ${e instanceof Error ? e.message : String(e)}`); }
  });

  return (
    <div className="rec-modal" role="dialog" aria-modal="true" aria-label={`Repair ${file.original_filename}`} onClick={() => { if (!busy) onClose(); }}>
      <div className="card repair-dialog col gap-3" ref={body.ref} onKeyDown={body.onKeyDown} onClick={e => e.stopPropagation()}>
        <div className="row between gap-3">
          <div className="fw-600 min-0 builder-item-name">Repair {file.original_filename}</div>
          <button className="btn ghost sm icon" aria-label="Close" disabled={busy} onClick={onClose}>{Icons.x}</button>
        </div>
        <div className="small">Which file is it now? The entry keeps its tags, links and job history.</div>

        {suggested.length > 0 && (
          <div className="col gap-2">
            <span className="tag-key">Suggested</span>
            <ChoiceRows label="Suggested files" choices={suggested} picked={picked?.id ?? null} busy={busy} onPick={setPicked} />
          </div>
        )}
        <div className="col gap-2">
          <span className="tag-key">In the library</span>
          <input className="input" placeholder="Search files…" aria-label="Search files" value={search} onChange={e => setSearch(e.target.value)} />
          {status === 'error' && <LoadError what="the library" error={loadError} onRetry={refetch} />}
          {status === 'ready' && found.length === 0 && <span className="small muted">{q ? 'No matching files' : 'No other files of this kind'}</span>}
          <ChoiceRows label="Library files" picked={picked?.id ?? null} busy={busy} onPick={setPicked}
                      choices={found.slice(0, SHOWN).map(f => ({ id: f.id, filename: f.original_filename, folder: f.folder, size_bytes: f.size_bytes }))} />
          {found.length > SHOWN && <span className="tiny muted">{found.length - SHOWN} more. Search to narrow the list.</span>}
        </div>

        {error && <div className="notice err" role="alert">{error}</div>}
        {picked && (
          <div className="small lost-path" role="status">
            {file.original_filename} becomes <strong>{picked.folder === '/' ? '' : picked.folder}/{picked.filename}</strong>. That file’s own tags, links and
            history are added to this entry.
          </div>
        )}
        <div className="row gap-2 wrap between">
          <label className={`btn ghost sm repair-upload${busy ? ' disabled' : ''}`}>
            {Icons.upload} Upload the file
            <input type="file" className="file-input-hidden" disabled={busy} accept={ACCEPT[file.kind]}
                   onChange={e => { const f = e.target.files?.[0]; e.target.value = ''; if (f) void upload(f); }} />
          </label>
          <span className="row gap-2">
            <button className="btn ghost sm" disabled={busy} onClick={onClose}>Cancel</button>
            <button className="btn primary sm" disabled={busy || !picked}
                    onClick={() => { if (picked) void run(() => repairFile(file.id, picked.id)); }}>{busy ? 'Repairing…' : 'Repair'}</button>
          </span>
        </div>
      </div>
    </div>
  );
}
