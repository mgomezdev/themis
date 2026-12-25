// Files, "Lost & duplicates" tab: entries whose file is gone from the disk (repair or remove), and files that are there twice.
import { useEffect, useState } from 'react';
import { Icons } from '../../components/icons';
import { ConfirmButton, Empty, ListState, LoadError, SectionHeader } from '../../components/ui';
import { deleteFile, getDuplicateFiles, type CachedVersionRef, type DuplicateFiles, type FileUses, type LostFile } from '../../api/files';
import type { FileId } from '../../api/ids';
import { useResource, type Resource } from '../../api/resource';
import type { LibraryFile } from '../../data/types';
import { fmtBytes } from '../../data/helpers';
import { DeleteVersionsDialog } from './dialogs';

const count = (n: number, one: string, many = `${one}s`) => (n ? [`${n} ${n === 1 ? one : many}`] : []);

/** "2 jobs · 1 part · 3 tags": what an entry still holds, or that it holds nothing. */
function holds(file: LibraryFile, uses?: FileUses): string {
  const what = [
    ...(uses ? [...count(uses.jobs, 'job'), ...count(uses.projects, 'project'), ...count(uses.parts, 'part'),
      ...count(uses.sliced_versions, 'sliced version'), ...count(uses.linked_files, 'linked file')]
      : file.part_names.map(p => `part: ${p}`)),
    ...count(file.tags.length, 'tag'),
  ];
  return what.join(' · ');
}

const path = (f: LibraryFile) => `${f.folder === '/' ? '' : f.folder}/${f.original_filename}`;

export function LostFilesPanel({ lost, onRepair, onOpen, onChanged }: {
  lost: Omit<Resource<LostFile[]>, 'setData'>; onRepair: (entry: LostFile) => void; onOpen: (f: LibraryFile) => void; onChanged: () => void;
}) {
  const dup = useResource<DuplicateFiles[]>(getDuplicateFiles, [], [lost.data]);
  const [ticked, setTicked] = useState<ReadonlySet<FileId>>(new Set());
  const [busy, setBusy] = useState(false);
  const [problems, setProblems] = useState<string[]>([]);
  const [choice, setChoice] = useState<{ file: LibraryFile; versions: CachedVersionRef[] } | null>(null);

  useEffect(() => {                                              // what was repaired or removed is no longer selected
    const there = new Set(lost.data.map(l => l.file.id));
    setTicked(t => (([...t].every(id => there.has(id))) ? t : new Set([...t].filter(id => there.has(id)))));
  }, [lost.data]);

  async function remove(files: LibraryFile[], versions?: 'delete' | 'keep') {
    setBusy(true);
    const failed: string[] = [];
    for (const file of files) {
      try {
        const res = await deleteFile(file.id, versions);
        if (!('needsChoice' in res)) continue;
        if (files.length === 1) setChoice({ file, versions: res.versions });
        else failed.push(`${path(file)}: it has sliced versions. Remove it on its own to choose what happens to them.`);
      } catch (e) { failed.push(`${path(file)}: ${e instanceof Error ? e.message : String(e)}`); }
    }
    setProblems(failed);
    setBusy(false);
    onChanged();
  }

  const toggle = (id: FileId) => setTicked(t => { const n = new Set(t); if (n.has(id)) n.delete(id); else n.add(id); return n; });
  const chosen = lost.data.filter(l => ticked.has(l.file.id)).map(l => l.file);
  const all = lost.data.length > 0 && chosen.length === lost.data.length;

  return (
    <div className="col gap-4">
      {problems.length > 0 && (
        <div className="notice err row between gap-3" role="alert">
          <span className="col gap-2 min-0">{['Not removed:', ...problems].map(p => <span key={p} className="small lost-path">{p}</span>)}</span>
          <button className="btn ghost sm icon" aria-label="Dismiss" onClick={() => setProblems([])}>{Icons.x}</button>
        </div>
      )}

      <section className="card col gap-3" aria-label="Lost files">
        <SectionHeader title="Lost files" sub="Not on the disk any more. Repair points the entry at the file it is now; Remove gives it up." />
        {lost.status === 'error' && <LoadError what="the lost files" error={lost.error} onRetry={lost.refetch} />}
        {lost.data.length === 0 ? (
          <ListState status={lost.status} what="the lost files" empty={<Empty title="Nothing is lost" sub="Every library file is on the disk." icon={Icons.check} />} />
        ) : (
          <>
            <div className="row between gap-3 wrap" role="group" aria-label="Selected lost files">
              <label className="row gap-2 small files-select-all">
                <input type="checkbox" checked={all} ref={el => { if (el) el.indeterminate = chosen.length > 0 && !all; }}
                       onChange={() => setTicked(all ? new Set() : new Set(lost.data.map(l => l.file.id)))} />
                Select all
              </label>
              <ConfirmButton disabled={busy || chosen.length === 0} confirmLabel="Remove" onConfirm={() => void remove(chosen)}
                             prompt={`Remove ${chosen.length} lost ${chosen.length === 1 ? 'file' : 'files'} with tags and part links? Job history stays.`}>
                {Icons.trash} Remove selected{chosen.length > 0 ? ` (${chosen.length})` : ''}
              </ConfirmButton>
            </div>
            <ul className="part-lines">
              {lost.data.map(entry => {
                const { file, used_by, suggestions } = entry;
                const likely = suggestions[0];
                return (
                  <li key={file.id} className="row gap-3 wrap part-line">
                    <label className="file-list-hit"><input type="checkbox" aria-label={`Select ${path(file)}`} checked={ticked.has(file.id)} onChange={() => toggle(file.id)} /></label>
                    <span className="col grow lost-entry">
                      <span className="lost-path">{file.original_filename}</span>
                      <span className="tiny muted lost-path">was in {file.folder || '/'} · {fmtBytes(file.size_bytes)}</span>
                      <span className="tiny muted">{holds(file, used_by) || 'Nothing uses it'}</span>
                      {likely && <span className="tiny lost-path">{likely.reason === 'same_content' ? 'Same content' : 'Same name'} as {likely.folder === '/' ? '' : likely.folder}/{likely.filename}</span>}
                    </span>
                    <span className="row gap-2 wrap">
                      <button className="btn sm" disabled={busy} aria-label={`Repair ${path(file)}`} onClick={() => onRepair(entry)}>Repair…</button>
                      <ConfirmButton disabled={busy} confirmLabel="Remove" ariaLabel={`Remove ${path(file)}`} onConfirm={() => void remove([file])}
                                     prompt={`Remove “${file.original_filename}” with its tags and part links?${used_by.jobs ? ' Its job history stays.' : ''}`}>Remove</ConfirmButton>
                    </span>
                  </li>
                );
              })}
            </ul>
          </>
        )}
      </section>

      <section className="card col gap-3" aria-label="Duplicates">
        <SectionHeader title="Duplicates" sub="Files with exactly the same content in more than one place. Each has its own tags, links and history." />
        {dup.status === 'error' && <LoadError what="the duplicates" error={dup.error} onRetry={dup.refetch} />}
        {dup.data.length === 0 ? (
          <ListState status={dup.status} what="the duplicates" empty={<Empty title="No duplicates" sub="Every library file is there once." icon={Icons.check} />} />
        ) : dup.data.map(group => (
          <div key={group.content_hash} className="part-link" role="group" aria-label={`${group.files.length} copies of ${group.files[0]!.original_filename}`}>
            <span className="small fw-600">{group.files.length} copies, {fmtBytes(group.size_bytes)} each</span>
            <ul className="part-lines">
              {group.files.map(file => (
                <li key={file.id} className="row gap-3 wrap part-line">
                  <span className="col grow lost-entry">
                    <button className="file-list-open lost-path" onClick={() => onOpen(file)}>{path(file)}</button>
                    {holds(file) && <span className="tiny muted lost-path">{holds(file)}</span>}
                  </span>
                  <ConfirmButton disabled={busy} ariaLabel={`Delete ${path(file)}`} prompt={`Delete “${path(file)}” from the disk?`}
                                 onConfirm={() => void remove([file])}>Delete</ConfirmButton>
                </li>
              ))}
            </ul>
          </div>
        ))}
      </section>

      {choice && (
        <DeleteVersionsDialog file={choice.file} versions={choice.versions} onCancel={() => setChoice(null)}
                              onChoose={c => { const { file } = choice; setChoice(null); void remove([file], c); }} />
      )}
    </div>
  );
}
