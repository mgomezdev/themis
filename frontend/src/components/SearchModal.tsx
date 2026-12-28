import { useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { Icons } from './icons';
import { listJobHistory, type ApiHistoryJob, type ApiJob } from '../api/queue';
import type { Printer, LibraryFile } from '../data/types';
import { getOrders, type ApiOrder } from '../api/orders';
import { getFiles } from '../api/files';
import { getProjects, type Project } from '../api/projects';

interface SearchModalProps {
  open: boolean;
  onClose: () => void;
  jobs: ApiJob[];
  printers: Printer[];
}

interface SearchResult {
  key: string;
  group: 'Projects' | 'Jobs' | 'Orders' | 'Files' | 'Printers';
  label: string;
  sublabel: string;
  onSelect: () => void;
}

const MAX_PER_GROUP = 8;
const HISTORY_LIMIT = 1000;   // the server's default of 100 would drop older work

/** Every word of the query, in any order, so "acme bracket" finds Acme's bracket job. */
function matches(words: string[], ...fields: (string | number | null | undefined)[]): boolean {
  const haystack = fields.filter(f => f != null).join(' ').toLowerCase();
  return words.every(w => haystack.includes(w));
}

const customerOf = (p: Project | undefined): string => p?.customer_name || p?.customer || '';

export function SearchModal({ open, onClose, jobs, printers }: SearchModalProps) {
  const navigate = useNavigate();
  const [query, setQuery] = useState('');
  const [orders, setOrders] = useState<ApiOrder[]>([]);
  const [files, setFiles] = useState<LibraryFile[]>([]);
  const [named, setNamed] = useState<LibraryFile[]>([]);         // also files that are gone, for the names of the jobs that printed them
  const [projects, setProjects] = useState<Project[]>([]);
  const [history, setHistory] = useState<ApiHistoryJob[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [failed, setFailed] = useState(false);

  // Refetched on every open (the last results stay up meanwhile), so work finished since then is found.
  useEffect(() => {
    if (!open) return;
    setQuery('');
    setFailed(false);
    let alive = true;
    const load = <T,>(promise: Promise<T>, set: (value: T) => void) =>
      promise.then(value => { if (alive) set(value); }).catch(e => { console.error(e); if (alive) setFailed(true); });   // one failed list leaves the others searchable
    void Promise.all([
      load(getOrders(), setOrders),
      load(getFiles(), setFiles),
      load(getFiles({ includeRemoved: true }), setNamed),
      load(getProjects(), setProjects),
      load(listJobHistory(HISTORY_LIMIT), setHistory),
    ]).then(() => { if (alive) setLoaded(true); });
    return () => { alive = false; };
  }, [open]);

  useEffect(() => {
    if (!open) return;
    function onKeyDown(e: KeyboardEvent) {
      if (e.key === 'Escape') { e.preventDefault(); onClose(); }
    }
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [open, onClose]);

  const fileNameById = useMemo(() => {
    const m = new Map<number, string>();
    for (const f of named) m.set(f.id, f.original_filename);
    return m;
  }, [named]);

  const orderById = useMemo(() => {
    const m = new Map<number, ApiOrder>();
    for (const o of orders) m.set(o.id, o);
    return m;
  }, [orders]);

  const projectById = useMemo(() => new Map(projects.map(p => [p.id, p])), [projects]);

  const results = useMemo(() => {
    const words = query.trim().toLowerCase().split(/\s+/).filter(Boolean);
    if (words.length === 0) return [] as SearchResult[];

    const projectResults: SearchResult[] = [...projects]
      .sort((a, b) => b.id - a.id)
      .filter(p => matches(words, p.name, customerOf(p), p.id))
      .map(p => ({
        key: `project-${p.id}`,
        group: 'Projects',
        label: p.name,
        sublabel: [customerOf(p), `Project #${p.id}`].filter(Boolean).join(' · '),
        onSelect: () => navigate(`/projects/${p.id}`),
      }));

    // The live queue first (its statuses are current), then finished work it no longer holds.
    const queued = new Set(jobs.map(j => j.id));
    const past = history.filter(j => !queued.has(j.id));
    const liveResults: SearchResult[] = [];
    const pastResults: SearchResult[] = [];
    for (const j of [...jobs, ...past]) {
      const fileName = ('file_name' in j ? j.file_name : null) || fileNameById.get(j.uploaded_file_id) || '';
      const order = j.order_id != null ? orderById.get(j.order_id) : undefined;
      const project = j.project_id != null ? projectById.get(j.project_id) : undefined;
      if (!matches(words, j.name, fileName, j.id, order?.title, project?.name, customerOf(project))) continue;
      const finished = 'completed_at' in j && j.completed_at ? new Date(j.completed_at).toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' }) : null;
      (queued.has(j.id) ? liveResults : pastResults).push({
        key: `job-${j.id}`,
        group: 'Jobs',
        label: j.name || (fileName || `Job #${j.id}`) + (j.plate_number > 1 ? ` · plate ${j.plate_number}` : ''),
        sublabel: [project?.name ?? (order && `Order: ${order.title}`), `#${j.id}`, j.status, finished].filter(Boolean).join(' · '),
        onSelect: () => navigate(`/jobs/${j.id}`),
      });
    }

    const orderResults: SearchResult[] = [];
    for (const o of orders) {
      if (matches(words, o.title, o.customer, o.id)) {
        orderResults.push({
          key: `order-${o.id}`,
          group: 'Orders',
          label: o.title,
          sublabel: `${o.customer} · Order #${o.id}`,
          onSelect: () => navigate('/orders'),
        });
      }
    }

    const fileResults: SearchResult[] = [];
    for (const f of files) {
      if (matches(words, f.original_filename)) {
        fileResults.push({
          key: `file-${f.id}`,
          group: 'Files',
          label: f.original_filename,
          sublabel: `${f.folder || 'Library'}${f.kind === 'gcode' || f.kind === 'gcode_3mf' ? ' · sliced gcode' : ''}`,
          onSelect: () => navigate(`/files?file=${f.id}`),
        });
      }
    }

    const printerResults: SearchResult[] = [];
    for (const p of printers) {
      if (matches(words, p.name, p.nickname)) {
        printerResults.push({
          key: `printer-${p.id}`,
          group: 'Printers',
          label: p.nickname || p.name,
          sublabel: p.model,
          onSelect: () => navigate('/fleet'),
        });
      }
    }

    return [
      ...projectResults.slice(0, MAX_PER_GROUP),
      // Capped separately: a big order in the queue must not hide the earlier work being looked for.
      ...liveResults.slice(0, MAX_PER_GROUP),
      ...pastResults.slice(0, MAX_PER_GROUP),
      ...orderResults.slice(0, MAX_PER_GROUP),
      ...fileResults.slice(0, MAX_PER_GROUP),
      ...printerResults.slice(0, MAX_PER_GROUP),
    ];
  }, [query, jobs, history, projects, orders, files, printers, fileNameById, orderById, projectById, navigate]);

  const grouped = useMemo(() => {
    const groups: { group: string; items: SearchResult[] }[] = [];
    for (const r of results) {
      let g = groups.find(g => g.group === r.group);
      if (!g) { g = { group: r.group, items: [] }; groups.push(g); }
      g.items.push(r);
    }
    return groups;
  }, [results]);

  function select(r: SearchResult) {
    r.onSelect();
    onClose();
  }

  function onInputKeyDown(e: React.KeyboardEvent<HTMLInputElement>) {
    if (e.key === 'Enter' && results.length > 0) {
      e.preventDefault();
      select(results[0]!);
    }
  }

  if (!open) return null;

  return (
    <div
      onClick={onClose}
      style={{
        position: 'fixed', inset: 0, background: 'var(--scrim)', zIndex: 1000,
        display: 'flex', alignItems: 'flex-start', justifyContent: 'center', paddingTop: '12vh',
      }}
    >
      <div
        onClick={e => e.stopPropagation()}
        className="card"
        style={{ width: 560, maxWidth: '90vw', maxHeight: '70vh', display: 'flex', flexDirection: 'column', overflow: 'hidden' }}
      >
        <div className="row gap-2" style={{ alignItems: 'center', padding: '10px 14px', borderBottom: '1px solid var(--border-1)' }}>
          {Icons.search}
          <input
            autoFocus
            value={query}
            onChange={e => setQuery(e.target.value)}
            onKeyDown={onInputKeyDown}
            aria-label="Search"
            placeholder="Search projects, jobs, files…"
            className="input"
            style={{ border: 'none', flex: 1, background: 'transparent' }}
          />
          <button className="btn ghost sm" onClick={onClose}>Close</button>
        </div>
        <div style={{ overflowY: 'auto', padding: query.trim() ? '6px 0' : 0 }}>
          {!loaded && query.trim() && (
            <div className="muted small" style={{ padding: '12px 14px' }}>Loading…</div>
          )}
          {failed && query.trim() && (
            <div role="alert" className="notice err small">Some lists failed to load, so results may be missing. Close and reopen to retry.</div>
          )}
          {loaded && query.trim() && results.length === 0 && (
            <div className="muted small" style={{ padding: '12px 14px' }}>No results</div>
          )}
          {grouped.map(g => (
            <div key={g.group}>
              <div className="muted small" style={{ padding: '6px 14px' }}>{g.group}</div>
              {g.items.map(r => (
                <button
                  key={r.key}
                  onClick={() => select(r)}
                  className="row gap-2"
                  style={{
                    width: '100%', textAlign: 'left', padding: '8px 14px', border: 'none',
                    background: 'transparent', cursor: 'pointer', alignItems: 'baseline', flexWrap: 'wrap',
                  }}
                >
                  <span>{r.label}</span>
                  <span className="muted small">{r.sublabel}</span>
                </button>
              ))}
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
