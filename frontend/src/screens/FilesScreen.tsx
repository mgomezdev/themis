import { useState, useMemo, useEffect } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { fmtBytes } from '../data/helpers';
import { Icons } from '../components/icons';
import { Empty, ListState, LoadError } from '../components/ui';
import type { LibraryFile, FolderNode } from '../data/types';
import {
  useFiles,
  uploadLibraryFile,
  createFolder,
  deleteFolder,
  updateFile,
  deleteFile,
  addFileTag,
  removeFileTag,
  rescanLibrary,
  getFolderDirs,
  getLostFiles,
} from '../api/files';
import { useResource } from '../api/resource';
import { LostFilesPanel } from './files/LostFilesPanel';
import { RepairDialog } from './files/RepairDialog';
import type { CachedVersionRef, FileKindFilter, LostFile } from '../api/files';
import { useTags } from '../api/tags';
import { DeleteFolderButton, FolderCard } from './files/FolderTree';
import { FileListTable } from './files/FileListTable';
import { loadFilesView, saveFilesView, type FilesView } from './files/model';
import { SourceCatalogPanel } from './files/SourceCatalogPanel';
import { FacetGroup, FilterCard } from './files/FilterCard';
import { FileDetailPanel, FileThumb } from './files/FileDetailPanel';
import { versionSummary } from './files/palette';
import { DeleteVersionsDialog, FolderPicker } from './files/dialogs';
import { runPool } from '../components/quickAdd';
import { parsePositiveId, type FileId, type TagId } from '../api/ids';

// -------------------------------------------------------------------------
// helpers
// -------------------------------------------------------------------------

/** Files deleted at a time in a bulk delete. */
const BULK_LIMIT = 4;

// Empty root for the folder tree before /dirs resolves.
const EMPTY_TREE: FolderNode = { name: 'All files', path: '', count: 0, others: 0, children: {} };

const folderAt = (tree: FolderNode, path: string): FolderNode | undefined =>
  path.split('/').filter(Boolean).reduce<FolderNode | undefined>((node, name) => node?.children[name], tree);

type FilesTab = 'library' | 'lost' | 'sources';

function FilesTabBar({ tab, lost, setTab }: { tab: FilesTab; /** how many files are lost */ lost: number; setTab: (t: FilesTab) => void }) {
  return (
    <div className="row gap-2 wrap files-tabs">
      <button className={`btn sm ${tab === 'library' ? 'primary' : 'ghost'}`}
              onClick={() => setTab('library')}>Library</button>
      <button className={`btn sm ${tab === 'lost' ? 'primary' : 'ghost'}`}
              onClick={() => setTab('lost')}>Lost &amp; duplicates{lost > 0 ? ` (${lost})` : ''}</button>
      <button className={`btn sm ${tab === 'sources' ? 'primary' : 'ghost'}`}
              onClick={() => setTab('sources')}>Sources</button>
    </div>
  );
}

// -------------------------------------------------------------------------
// FileThumb — image when available, gradient fallback otherwise
// -------------------------------------------------------------------------

export function FilesScreen() {
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const fileParam = searchParams.get('file') ?? '';
  const linkedFileId = parsePositiveId(fileParam);
  const [tab, setTab] = useState<FilesTab>('library');
  const [currentFolder, setCurrentFolder] = useState('');
  const [activeTags, setActiveTags] = useState<string[]>([]);
  const [sort, setSort] = useState('updated');
  const [kind, setKind] = useState<FileKindFilter>('all');
  const [view, setView] = useState<FilesView>(loadFilesView);
  const [deleteChoice, setDeleteChoice] = useState<{ file: LibraryFile; versions: CachedVersionRef[] } | null>(null);
  const [selected, setSelected] = useState<LibraryFile | null>(null);
  const [openFolders, setOpenFolders] = useState<Set<string>>(new Set());
  const [folderExpanded, setFolderExpanded] = useState(true);
  const [filterExpanded, setFilterExpanded] = useState(true);
  const [selectedIds, setSelectedIds] = useState<Set<FileId>>(new Set());
  const [movePicker, setMovePicker] = useState<{ ids: FileId[] } | null>(null);
  const [repairing, setRepairing] = useState<Pick<LostFile, 'file' | 'suggestions'> | null>(null);
  const [done, setDone] = useState<string | null>(null);         // what the last rescan or repair did

  const filter = useMemo(() => ({
    folder: currentFolder || undefined,
    tags: activeTags.length ? activeTags : undefined,
    sort,
    kind,
  }), [currentFolder, activeTags, sort, kind]);
  const { files: loaded, refetch, status: loadStatus, error: loadError } = useFiles(filter);
  const { tags } = useTags();

  // The lost list looks at the disk: a file that is back (a drive that was away) is not lost any more, whatever the older file list says.
  const lostNow = useResource<{ of: LibraryFile[] | null; list: LostFile[] }>(
    () => getLostFiles().then(list => ({ of: loaded, list })), { of: null, list: [] }, [loaded]);
  const lost = { ...lostNow, data: lostNow.data.list };
  const files = useMemo(() => {
    if (lostNow.data.of !== loaded) return loaded;
    const gone = new Set(lostNow.data.list.map(l => l.file.id));
    return loaded.map(f => (f.missing && !gone.has(f.id) ? { ...f, missing: false } : f));
  }, [loaded, lostNow.data]);

  // Folder tree comes from the real on-disk dirs (so empty folders show too);
  // re-fetched whenever the files are (every mutation calls refetch()).
  const [dirs, setDirs] = useState<FolderNode>(EMPTY_TREE);
  useEffect(() => { getFolderDirs().then(setDirs).catch(console.error); }, [loaded]);
  const tree = dirs;

  const tagCounts = useMemo(() => {
    const c: Record<string, number> = {};
    for (const f of files) for (const t of f.tags) c[t.name] = (c[t.name] ?? 0) + 1;
    return c;
  }, [files]);

  // facet groups derived from the real tag catalog, grouped by category
  const facetGroups = useMemo<FacetGroup[]>(() => {
    const g: Record<string, string[]> = {};
    for (const t of tags) (g[t.category || 'Other'] ||= []).push(t.name);
    return Object.entries(g).map(([label, names]) => ({ label, tags: names }));
  }, [tags]);

  const sorted = useMemo(() => {
    const arr = [...files];
    if (sort === 'name') arr.sort((a, b) => a.original_filename.localeCompare(b.original_filename));
    else if (sort === 'size') arr.sort((a, b) => b.size_bytes - a.size_bytes);
    return arr;
  }, [files, sort]);

  const toggleTag = (t: string) =>
    setActiveTags(activeTags.includes(t) ? activeTags.filter(x => x !== t) : [...activeTags, t]);

  const toggleFolder = (p: string) => {
    const n = new Set(openFolders);
    if (n.has(p)) n.delete(p); else n.add(p);
    setOpenFolders(n);
  };

  const currentNode = currentFolder ? folderAt(tree, currentFolder) : undefined;
  const chooseView = (v: FilesView) => { setView(v); saveFilesView(v); };

  const breadcrumb = currentFolder === ''
    ? 'Workshop'
    : currentFolder.split('/').filter(Boolean).join(' / ');

  // -- operations --------------------------------------------------------

  async function handleUpload(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    if (!file) return;
    try {
      const uploaded = await uploadLibraryFile(file, currentFolder || '/Job Uploads');
      refetch();
      // A pre-sliced file arrives with unknown machine eligibility: open its drawer so the user records which printers it is for
      // right away (BIZ-263). The drawer follows the live row, so it fills in once the refetch lands.
      if (uploaded?.eligibility && !uploaded.eligibility.known) setSelected(uploaded);
    } catch (err) {
      window.alert(String(err));
    }
    e.target.value = '';
  }

  async function handleNewFolder() {
    const parentLabel = currentFolder ? `“${breadcrumb}”` : 'the library root';
    const name = window.prompt(`New folder name (inside ${parentLabel})`);
    if (!name) return;
    const path = `${currentFolder || ''}/${name}`.replace(/\/+/g, '/');
    try { await createFolder(path); refetch(); }
    catch (err) { window.alert(String(err)); }
  }

  async function handleDeleteFolder(path: string) {
    try {
      await deleteFolder(path);
      if (currentFolder === path || currentFolder.startsWith(`${path}/`)) setCurrentFolder('');
      refetch();
    } catch (err) {
      window.alert(err instanceof Error ? err.message : String(err));
    }
  }

  async function handleRescan() {
    try {
      const { added, moved, missing } = await rescanLibrary();
      setDone(`Rescan done: ${added} new, ${moved} found in another place, ${missing} lost.`);
      refetch();
    } catch (err) { window.alert(String(err)); }
  }

  function openRepair(f: LibraryFile) {
    setRepairing(lost.data.find(l => l.file.id === f.id) ?? { file: f, suggestions: [] });
  }

  function repaired(now: LibraryFile) {
    setDone(`Repaired: ${repairing?.file.original_filename} is now ${now.folder === '/' ? '' : now.folder}/${now.original_filename}.`);
    setRepairing(null);
    refetch();
  }

  async function handleRename(f: LibraryFile) {
    const name = window.prompt('Rename file', f.original_filename);
    if (!name || name === f.original_filename) return;
    try { await updateFile(f.id, { name }); setSelected(null); refetch(); }
    catch (err) { window.alert(String(err)); }
  }

  function handleMove(f: LibraryFile) {
    setMovePicker({ ids: [f.id] });
  }

  async function handleDelete(f: LibraryFile) {
    // A model with cached versions gets its own dialog (from the server's 409) instead of a second confirm.
    const ask = f.missing ? `Remove ${f.original_filename} with its tags and part links? Job history stays.` : `Delete ${f.original_filename}?`;
    if (!(f.sliced_version_count > 0) && !window.confirm(ask)) return;
    try {
      const res = await deleteFile(f.id);
      if ('needsChoice' in res) { setDeleteChoice({ file: f, versions: res.versions }); return; }
      setSelected(null); refetch();
    } catch (err) { deleteFailed(err); }
  }

  /** The reason can be that the list is out of date: a lost file that is back on the disk is not lost any more. */
  function deleteFailed(err: unknown) {
    window.alert(err instanceof Error ? err.message : String(err));
    setSelected(null); refetch();
  }

  async function finishDelete(choice: 'delete' | 'keep') {
    const pending = deleteChoice;
    setDeleteChoice(null);
    if (!pending) return;
    try { await deleteFile(pending.file.id, choice); setSelected(null); refetch(); }
    catch (err) { deleteFailed(err); }
  }

  // -- bulk selection ----------------------------------------------------

  const toggleSelect = (id: FileId) => setSelectedIds(prev => {
    const n = new Set(prev); if (n.has(id)) n.delete(id); else n.add(id); return n;
  });
  const clearSelection = () => setSelectedIds(new Set());
  const selectAll = () => setSelectedIds(new Set(sorted.map(f => f.id)));
  const nameOf = (id: FileId) => files.find(f => f.id === id)?.original_filename ?? `#${id}`;

  // drop selections for files that vanished after a refetch
  useEffect(() => {
    setSelectedIds(prev => {
      const present = new Set(files.map(f => f.id));
      const next = new Set([...prev].filter(id => present.has(id)));
      return next.size === prev.size ? prev : next;
    });
  }, [files]);

  function openBulkMove() {
    if (selectedIds.size) setMovePicker({ ids: [...selectedIds] });
  }

  async function applyMove(folder: string) {
    const ids = movePicker?.ids ?? [];
    const failed: string[] = [];
    let ok = 0;
    // One at a time: two files with the same name moving into one folder at once could both find the name free.
    for (const id of ids) {
      const f = files.find(x => x.id === id);
      if (f && f.folder === folder) continue; // already in the destination
      try { await updateFile(id, { folder }); ok++; }
      catch { failed.push(nameOf(id)); }
    }
    setMovePicker(null);
    clearSelection();
    setSelected(null);
    refetch();
    if (failed.length) window.alert(`Moved ${ok}. Failed ${failed.length}: ${failed.join(', ')}`);
  }

  async function bulkDelete() {
    const ids = [...selectedIds];
    if (!ids.length) return;
    if (!window.confirm(`Delete ${ids.length} file${ids.length > 1 ? 's' : ''}?`)) return;
    const skipped: string[] = [];                                // with the server's reason
    const withVersions: string[] = [];
    let ok = 0;
    const results = await runPool(ids, BULK_LIMIT, id => deleteFile(id));
    results.forEach((r, i) => {
      const name = nameOf(ids[i]!);
      if (r.status === 'rejected') skipped.push(`${name}: ${r.reason instanceof Error ? r.reason.message : String(r.reason)}`);
      else if ('needsChoice' in r.value) withVersions.push(name);
      else ok++;
    });
    clearSelection();
    setSelected(null);
    refetch();
    if (skipped.length) {
      window.alert(`Deleted ${ok}. Skipped ${skipped.length}:\n${skipped.join('\n')}`);
    }
    if (withVersions.length) {
      window.alert(`Not deleted — these have cached sliced versions; delete them one at a time to choose what happens `
        + `to the versions: ${withVersions.join(', ')}`);
    }
  }

  async function handleAddTag(f: LibraryFile, tagId: TagId) {
    try { await addFileTag(f.id, tagId); refetch(); }
    catch (err) { window.alert(String(err)); }
  }

  async function handleRemoveTag(f: LibraryFile, tagId: TagId) {
    try { await removeFileTag(f.id, tagId); refetch(); }
    catch (err) { window.alert(String(err)); }
  }

  function handleUseInJob(f: LibraryFile) {
    navigate('/queue/new', { state: { libraryFileId: f.id } });
  }

  // keep the open detail panel in sync with the latest file data after refetch
  const selectedLive = files.find(f => f.id === (linkedFileId ?? selected?.id)) ?? null;

  const activeTab = linkedFileId ? 'library' : tab;
  function selectTab(next: FilesTab) {
    setTab(next);
    const params = new URLSearchParams(searchParams); params.delete('file'); setSearchParams(params, { replace: true });
  }
  function openDetails(file: LibraryFile) {
    setSelected(file);
    const params = new URLSearchParams(searchParams); params.delete('file'); setSearchParams(params, { replace: true });
  }
  function closeDetails() {
    setSelected(null);
    const params = new URLSearchParams(searchParams); params.delete('file'); setSearchParams(params, { replace: true });
  }

  // -- source catalogs --------------------------------------------------

  if (activeTab === 'sources') {
    return (
      <div>
        <FilesTabBar tab={activeTab} lost={lost.data.length} setTab={selectTab} />
        <SourceCatalogPanel />
      </div>
    );
  }

  const overlays = (
    <>
      {done && (
        <div className="notice info row between gap-3 files-done">
          <span className="small lost-path" role="status">{done}</span>
          <button className="btn ghost sm icon" aria-label="Dismiss" onClick={() => setDone(null)}>{Icons.x}</button>
        </div>
      )}
      {repairing && <RepairDialog file={repairing.file} suggestions={repairing.suggestions} onRepaired={repaired} onClose={() => setRepairing(null)} />}
    </>
  );

  // -- lost files and duplicates ------------------------------------------

  if (activeTab === 'lost') {
    return (
      <div>
        <FilesTabBar tab={activeTab} lost={lost.data.length} setTab={selectTab} />
        {overlays}
        <LostFilesPanel lost={lost} onRepair={setRepairing} onChanged={refetch}
                        onOpen={f => { setTab('library'); setCurrentFolder(''); setActiveTags([]); setKind('all'); openDetails(f); }} />
      </div>
    );
  }

  // -- library tab -------------------------------------------------------

  return (
    <div>
      <FilesTabBar tab={activeTab} lost={lost.data.length} setTab={selectTab} />
      {overlays}
      {lost.data.length > 0 && (
        <div className="notice warn row between gap-3 wrap files-done">
          <span className="small">{lost.data.length === 1 ? '1 file is' : `${lost.data.length} files are`} not on the disk any more. Tags, links and history are kept.</span>
          <button className="btn sm" onClick={() => selectTab('lost')}>Review lost files</button>
        </div>
      )}
      <div className="files-layout" style={{
        display: 'grid',
        gridTemplateColumns: folderExpanded ? '240px 1fr' : 'auto 1fr',
        gap: 18,
        alignItems: 'flex-start',
        transition: 'grid-template-columns 200ms ease',
      }}>
        {/* LEFT: folder card */}
        <FolderCard
          expanded={folderExpanded}
          onToggle={() => setFolderExpanded(!folderExpanded)}
          currentFolder={currentFolder}
          setCurrentFolder={setCurrentFolder}
          breadcrumb={breadcrumb}
          tree={tree}
          openFolders={openFolders}
          toggleFolder={toggleFolder}
          onNewFolder={() => void handleNewFolder()}
          onDeleteFolder={path => void handleDeleteFolder(path)}
        />

        {/* RIGHT: header + toolbar + filters + grid */}
        <div className="col gap-4 min-0">
          {/* Header + toolbar */}
          <div className="row between files-toolbar" style={{ gap: 12, flexWrap: 'wrap' }}>
            <div className="col files-heading">
              <span className="tag-key">{currentFolder === '' ? 'Workshop' : 'Folder'}</span>
              <div className="row gap-2 wrap">
                <span className="files-title">{breadcrumb}</span>
                {currentNode && <DeleteFolderButton key={currentNode.path} node={currentNode} label="Delete this folder"
                                                    onDelete={path => void handleDeleteFolder(path)} />}
              </div>
              <div className="tiny muted files-count" style={{ marginTop: 2, whiteSpace: 'nowrap' }}>
                {sorted.length} {sorted.length === 1 ? 'file' : 'files'}
                {activeTags.length > 0 && (
                  <span> matching {activeTags.length} tag{activeTags.length > 1 ? 's' : ''}</span>
                )}
              </div>
            </div>
            <div className="row gap-2 wrap files-toolbar-actions">
              <label className="btn ghost sm" style={{ cursor: 'pointer' }}>
                <span style={{ width: 14, height: 14, display: 'inline-flex' }}>{Icons.upload}</span>
                Upload
                <input type="file" style={{ display: 'none' }} onChange={e => void handleUpload(e)} />
              </label>
              <button className="btn ghost sm" onClick={() => void handleNewFolder()}>
                <span style={{ width: 14, height: 14, display: 'inline-flex' }}>{Icons.plus}</span>
                New folder
              </button>
              <button className="btn ghost sm" onClick={() => void handleRescan()}>
                <span style={{ width: 14, height: 14, display: 'inline-flex' }}>{Icons.refresh}</span>
                Rescan
              </button>
              <select className="select" style={{ width: 'auto', paddingRight: 32 }}
                      value={sort} onChange={e => setSort(e.target.value)}>
                <option value="updated">Recently updated</option>
                <option value="name">Name (A–Z)</option>
                <option value="size">Largest first</option>
              </select>
              <select className="select" aria-label="File kind" style={{ width: 'auto', paddingRight: 32 }}
                      value={kind} onChange={e => setKind(e.target.value as FileKindFilter)}>
                <option value="all">All types</option>
                <option value="models">Models</option>
                <option value="sliced">Sliced gcode</option>
              </select>
              <div className="row files-view-toggle" role="group" aria-label="View">
                <button className="btn ghost icon sm" aria-label="Grid view" title="Grid view" aria-pressed={view === 'grid'}
                        onClick={() => chooseView('grid')}>{Icons.grid}</button>
                <button className="btn ghost icon sm" aria-label="List view" title="List view" aria-pressed={view === 'list'}
                        onClick={() => chooseView('list')}>{Icons.list}</button>
              </div>
            </div>
          </div>

          {/* Tag facets card */}
          <FilterCard
            expanded={filterExpanded}
            onToggle={() => setFilterExpanded(!filterExpanded)}
            activeTags={activeTags}
            setActiveTags={setActiveTags}
            toggleTag={toggleTag}
            tagCounts={tagCounts}
            facetGroups={facetGroups}
          />

          {/* Selection bar: always there while files are listed */}
          {sorted.length > 0 && (
            <div className="card row between gap-3 wrap files-select-bar" role="group" aria-label="Selected files">
              <label className="row gap-2 small files-select-all">
                <input type="checkbox" checked={selectedIds.size === sorted.length}
                       ref={el => { if (el) el.indeterminate = selectedIds.size > 0 && selectedIds.size < sorted.length; }}
                       onChange={() => (selectedIds.size === sorted.length ? clearSelection() : selectAll())} />
                Select all
              </label>
              <span className="small fw-600 grow" aria-live="polite">{selectedIds.size > 0 ? `${selectedIds.size} selected` : ''}</span>
              <div className="row gap-2 wrap">
                <button className="btn ghost sm" aria-label="Move selected" disabled={selectedIds.size === 0} onClick={openBulkMove}>{Icons.files} Move</button>
                <button className="btn ghost sm" aria-label="Delete selected" disabled={selectedIds.size === 0}
                        onClick={() => void bulkDelete()}>{Icons.trash} Delete</button>
                <button className="btn ghost sm" aria-label="Clear selection" disabled={selectedIds.size === 0} onClick={clearSelection}>Clear</button>
              </div>
            </div>
          )}

          {/* Files, as a grid or a list */}
          {loadStatus === 'error' && <LoadError what="the library" error={loadError} onRetry={refetch} />}
          {sorted.length === 0 ? (
            <ListState status={loadStatus} what="the library"
                       empty={<Empty title="No files match" sub="Try removing a tag or picking a different folder." icon={Icons.files} />} />
          ) : view === 'list' ? (
            <FileListTable files={sorted} selectedIds={selectedIds} onToggle={toggleSelect} onOpen={openDetails} />
          ) : (
            <div style={{
              display: 'grid',
              gridTemplateColumns: 'repeat(auto-fill, minmax(180px, 1fr))',
              gap: 12,
            }}>
              {sorted.map(f => (
                <div key={f.id} className="card" style={{
                       padding: 10, cursor: 'pointer', position: 'relative',
                       borderColor: selectedIds.has(f.id)
                         ? 'var(--accent)'
                         : 'var(--accent-glow)',
                       boxShadow: selectedIds.has(f.id)
                         ? 'inset 0 0 0 1px var(--accent)'
                         : 'none',
                     }}
                     onClick={() => openDetails(f)}>
                  <label
                    onClick={e => e.stopPropagation()}
                    title="Select"
                    style={{
                      position: 'absolute', top: 8, left: 8, zIndex: 2,
                      display: 'inline-flex', alignItems: 'center', cursor: 'pointer',
                      background: 'rgba(0,0,0,0.45)', borderRadius: 0, padding: '3px 4px',
                    }}>
                    <input
                      type="checkbox"
                      aria-label={`Select ${f.original_filename}`}
                      checked={selectedIds.has(f.id)}
                      onChange={() => toggleSelect(f.id)}
                      style={{ cursor: 'pointer', margin: 0 }}
                    />
                  </label>
                  <FileThumb file={f} />
                  <div style={{
                    fontSize: 12, marginTop: 8, fontWeight: 500,
                    whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis',
                  }}>
                    {f.original_filename}
                  </div>
                  {f.missing && <div className="tiny text-err">Lost: not on the disk</div>}
                  {f.part_names.length > 0 && (
                    <div className="tiny muted file-card-part" title={f.part_names.join(', ')}>{f.part_names.join(', ')}</div>
                  )}
                  {f.sliced_version_count > 0 && (
                    <button className="elig" data-testid="sliced-badge"
                            title="Show its cached sliced versions"
                            onClick={e => { e.stopPropagation(); openDetails(f); }}
                            style={{ marginTop: 4, fontSize: 10, padding: '1px 6px', cursor: 'pointer',
                                     background: 'var(--accent-glow)', color: 'var(--accent-hi)', border: 'none' }}>
                      {f.sliced_version_count} sliced version{f.sliced_version_count === 1 ? '' : 's'}
                    </button>
                  )}
                  {f.sliced_version && (
                    <div className="tiny muted" data-testid="sliced-from-chip" style={{
                      marginTop: 4, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis',
                    }} title={versionSummary(f.sliced_version)}>
                      {f.sliced_version.source_filename ? `Sliced from ${f.sliced_version.source_filename}` : 'Sliced gcode'}
                      {' · '}{versionSummary(f.sliced_version)}
                    </div>
                  )}
                  <div className="row between" style={{ marginTop: 3 }}>
                    <span className="tiny muted nowrap">{fmtBytes(f.size_bytes)}</span>
                    <span className="tiny muted nowrap">
                      {f.plate_count} {f.plate_count === 1 ? 'plate' : 'plates'}
                    </span>
                  </div>
                  <div className="row gap-2" style={{ flexWrap: 'wrap', marginTop: 8 }}>
                    {f.tags.slice(0, 3).map(t => (
                      <span key={t.id} className="elig" style={{
                        fontSize: 9.5, padding: '1px 5px',
                        background: activeTags.includes(t.name) ? 'var(--accent-glow)' : 'var(--bg-0)',
                        color: activeTags.includes(t.name) ? 'var(--accent-hi)' : 'var(--text-3)',
                        borderColor: activeTags.includes(t.name) ? 'var(--accent-glow)' : undefined,
                      }}>{t.name}</span>
                    ))}
                    {f.tags.length > 3 && (
                      <span className="elig" style={{ fontSize: 9.5, padding: '1px 5px' }}>
                        +{f.tags.length - 3}
                      </span>
                    )}
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>

      {selectedLive && (
        <FileDetailPanel
          key={selectedLive.id}
          file={selectedLive}
          tags={tags}
          onClose={closeDetails}
          onRename={f => void handleRename(f)}
          onMove={handleMove}
          onDelete={f => void handleDelete(f)}
          onRepair={openRepair}
          onAddTag={(f, tagId) => void handleAddTag(f, tagId)}
          onRemoveTag={(f, tagId) => void handleRemoveTag(f, tagId)}
          onUseInJob={handleUseInJob}
          onEligibilitySaved={refetch}
          onPartsSaved={refetch}
          onThumbnailSaved={refetch}
        />
      )}

      {movePicker && (
        <FolderPicker
          count={movePicker.ids.length}
          onPick={folder => void applyMove(folder)}
          onClose={() => setMovePicker(null)}
        />
      )}

      {deleteChoice && (
        <DeleteVersionsDialog
          file={deleteChoice.file}
          versions={deleteChoice.versions}
          onChoose={choice => void finishDelete(choice)}
          onCancel={() => setDeleteChoice(null)}
        />
      )}
    </div>
  );
}
