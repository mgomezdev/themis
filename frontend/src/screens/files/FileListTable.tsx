// Files: the list view, one row per file.
import { fmtBytes } from '../../data/helpers';
import type { LibraryFile } from '../../data/types';
import type { FileId } from '../../api/ids';
import { FileThumb } from './FileDetailPanel';
import { versionSummary } from './palette';

/** "3 Jun 2026" in the viewer's locale; '—' for a time that can't be read. */
function day(iso: string): string {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? '—' : d.toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' });
}

export function FileListTable({ files, selectedIds, onToggle, onOpen }: {
  files: LibraryFile[]; selectedIds: ReadonlySet<FileId>; onToggle: (id: FileId) => void; onOpen: (f: LibraryFile) => void;
}) {
  return (
    <div className="card file-list">
      <table className="tbl">
        <thead>
          <tr>
            <th className="file-list-check" aria-label="Selected" />
            <th>Name</th>
            <th className="file-list-part">Part</th>
            <th className="file-list-wide">Folder</th>
            <th className="text-right">Size</th>
            <th className="file-list-wide text-right">Plates</th>
            <th className="file-list-wide">Added</th>
            <th className="file-list-wide">Tags</th>
          </tr>
        </thead>
        <tbody>
          {files.map(f => {
            const parts = f.part_names.join(', ');
            return (
              <tr key={f.id} className={selectedIds.has(f.id) ? 'selected' : undefined} onClick={() => onOpen(f)}>
                <td className="file-list-check" onClick={e => e.stopPropagation()}>
                  <label className="file-list-hit"><input type="checkbox" aria-label={`Select ${f.original_filename}`}
                         checked={selectedIds.has(f.id)} onChange={() => onToggle(f.id)} /></label>
                </td>
                <td className="file-list-name">
                  <div className="row gap-3">
                    <span className="file-list-thumb"><FileThumb file={f} bare /></span>
                    <span className="col min-0">
                      <button className="file-list-open" onClick={e => { e.stopPropagation(); onOpen(f); }}>{f.original_filename}</button>
                      {parts && <span className="tiny muted file-list-narrow">{parts}</span>}
                      {f.sliced_version && <span className="tiny muted" title={versionSummary(f.sliced_version)}>
                        {f.sliced_version.source_filename ? `Sliced from ${f.sliced_version.source_filename}` : 'Sliced gcode'}</span>}
                      {f.sliced_version_count > 0 && <span className="tiny muted">
                        {f.sliced_version_count} sliced version{f.sliced_version_count === 1 ? '' : 's'}</span>}
                      {f.missing && <span className="tiny text-err">Lost: not on the disk</span>}
                    </span>
                  </div>
                </td>
                <td className="file-list-part">{parts || <span className="muted">—</span>}</td>
                <td className="file-list-wide small muted">{f.folder || '/'}</td>
                <td className="text-right small nowrap">{fmtBytes(f.size_bytes)}</td>
                <td className="file-list-wide text-right small">{f.plate_count}</td>
                <td className="file-list-wide small nowrap">{day(f.uploaded_at)}</td>
                <td className="file-list-wide small">{f.tags.map(t => t.name).join(', ')}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
