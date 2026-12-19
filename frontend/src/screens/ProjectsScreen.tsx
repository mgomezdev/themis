import { useMemo, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { Icons } from '../components/icons';
import { Empty, ListState, LoadError } from '../components/ui';
import { ItemProgress } from '../components/ItemProgress';
import { progressCounts } from '../lib/progress';
import { HeldPartsCard } from '../components/HeldPartsCard';
import { useProjects, deleteProject, generateProject, type Project } from '../api/projects';
import { fmtDate as formatDate } from '../data/helpers';
import type { ProjectId } from '../api/ids';

type Filter = 'all' | 'pending' | 'active' | 'completed';

/** Customer filter key: a linked account, a typed-only name, or no customer at all. */
function customerKey(p: Project): string {
  if (p.customer_id != null) return `id:${p.customer_id}`;
  const t = p.customer.trim().toLowerCase();
  return t ? `text:${t}` : 'none';
}

function customerLabel(p: Project): string {
  return p.customer_id != null && p.customer_name ? p.customer_name : p.customer.trim();
}

function projectFilter(p: Project, f: Filter): boolean {
  switch (f) {
    case 'pending':   return p.jobs_total === 0;
    case 'active':    { const c = progressCounts(p); return p.jobs_total > 0 && c.done < c.total; }
    case 'completed': { const c = progressCounts(p); return p.jobs_total > 0 && c.total > 0 && c.done === c.total; }
    default:          return true;
  }
}

function summarise(p: Project) {
  const parts = p.items.length;
  const copies = p.items.reduce((s, i) => s + i.quantity, 0);
  if (parts === 0) return 'No parts yet';
  return `${parts} part${parts !== 1 ? 's' : ''} · ${copies} cop${copies !== 1 ? 'ies' : 'y'}`;
}

function ProjectCard({
  project,
  onOpen,
  onEdit,
  onDelete,
  onGenerate,
}: {
  project: Project;
  onOpen: () => void;
  onEdit: () => void;
  onDelete: () => void;
  onGenerate: () => void | Promise<void>;
}) {
  const [generating, setGenerating] = useState(false);
  const [error, setError] = useState('');
  const dueStr = formatDate(project.due_date);
  const isOverdue = project.due_date ? new Date(project.due_date) < new Date() : false;

  async function handleGenerate(e: React.MouseEvent) {
    e.stopPropagation();
    setGenerating(true);
    setError('');
    try {
      await onGenerate();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setGenerating(false);
    }
  }

  return (
    <div
      className="card"
      onClick={onOpen}
      style={{
        display: 'flex', flexDirection: 'column', gap: 10, padding: 16,
        cursor: 'pointer', transition: 'border-color 0.15s',
      }}
    >
      {/* Badges */}
      <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
        {project.order_type === 'customer' && (
          <span style={{
            fontSize: 10, fontWeight: 600, padding: '2px 7px', borderRadius: 10,
            background: 'var(--bg-2)', color: 'var(--text-3)',
            textTransform: 'uppercase', letterSpacing: '0.04em',
          }}>Customer</span>
        )}
        {project.on_hold && (
          <span className="tone-warn tint-bg tone-text" style={{ fontSize: 10, fontWeight: 600, padding: '2px 7px', borderRadius: 10, textTransform: 'uppercase', letterSpacing: '0.04em' }}>On hold</span>
        )}
        {project.stage !== 'queued' && (
          <span className="tone-warn tint-bg tone-text" style={{ fontSize: 10, fontWeight: 600, padding: '2px 7px', borderRadius: 10, textTransform: 'uppercase', letterSpacing: '0.04em' }}>{project.stage}</span>
        )}
        <span style={{ fontSize: 10, color: 'var(--text-4)', marginLeft: 'auto' }}>#{project.id}</span>
      </div>

      {/* Name + customer */}
      <div className="grow">
        <div style={{ fontWeight: 600, fontSize: 14, color: 'var(--text-1)' }}>{project.name}</div>
        {project.customer_id != null && project.customer_name ? (
          <div style={{ fontSize: 12, marginTop: 1 }}>
            <Link to={`/customers/${project.customer_id}`} onClick={e => e.stopPropagation()}
                  style={{ color: 'var(--accent)', textDecoration: 'none' }}>
              {project.customer_name}
            </Link>
          </div>
        ) : project.customer && (
          <div style={{ fontSize: 12, color: 'var(--text-3)', marginTop: 1 }}>{project.customer}</div>
        )}
        <div style={{ fontSize: 12, color: 'var(--text-4)', marginTop: 3 }}>{summarise(project)}</div>
      </div>

      {dueStr && (
        <div style={{ fontSize: 11, color: isOverdue ? 'var(--err)' : 'var(--text-3)' }}>
          Due {dueStr}
        </div>
      )}

      {(project.items_total > 0 || project.jobs_total > 0) && <ItemProgress p={project} />}

      {error && <div style={{ fontSize: 11, color: 'var(--err)' }}>{error}</div>}

      {/* Actions */}
      <div style={{ display: 'flex', gap: 6 }} onClick={e => e.stopPropagation()}>
        <button className="btn sm" onClick={onEdit} style={{ flex: 1 }}>Edit</button>
        <button
          className="btn primary sm"
          onClick={e => void handleGenerate(e)}
          disabled={generating || project.items.length === 0 || project.stage === 'draft'}
          title={project.stage === 'draft' ? 'Promote to planning before creating jobs' : undefined}
          style={{ flex: 1 }}
        >
          {generating ? 'Generating…' : 'Generate'}
        </button>
        <button className="btn ghost icon sm" onClick={e => { e.stopPropagation(); onDelete(); }} title="Delete">
          {Icons.trash}
        </button>
      </div>
    </div>
  );
}

export function ProjectsScreen() {
  const navigate = useNavigate();
  const { projects, refetch, status: loadStatus, error: loadError } = useProjects();
  const [filter, setFilter] = useState<Filter>('all');
  const [customerFilter, setCustomerFilter] = useState('');

  const customerOptions = useMemo(() => {
    const seen = new Map<string, string>();
    for (const p of projects) {
      const k = customerKey(p);
      if (k !== 'none' && !seen.has(k)) seen.set(k, customerLabel(p));
    }
    return [...seen].sort((a, b) => a[1].localeCompare(b[1]));
  }, [projects]);

  const forCustomer = customerFilter ? projects.filter(p => customerKey(p) === customerFilter) : projects;
  const visible = forCustomer.filter(p => projectFilter(p, filter));

  const filterCounts: Record<Filter, number> = {
    all:       forCustomer.length,
    pending:   forCustomer.filter(p => projectFilter(p, 'pending')).length,
    active:    forCustomer.filter(p => projectFilter(p, 'active')).length,
    completed: forCustomer.filter(p => projectFilter(p, 'completed')).length,
  };

  async function handleDelete(id: ProjectId) {
    if (!confirm('Delete this project?')) return;
    await deleteProject(id);
    refetch();
  }

  async function handleGenerate(id: ProjectId) {
    await generateProject(id);
    refetch();
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      <HeldPartsCard onCreated={refetch} />
      {/* Filter tabs */}
      <div style={{ display: 'flex', gap: 4, alignItems: 'center', flexWrap: 'wrap' }}>
        {(['all', 'pending', 'active', 'completed'] as Filter[]).map(f => (
          <button
            key={f}
            className={`btn sm ${filter === f ? 'primary' : 'ghost'}`}
            onClick={() => setFilter(f)}
            style={{ textTransform: 'capitalize' }}
          >
            {f}
            {filterCounts[f] > 0 && (
              <span style={{ marginLeft: 5, opacity: 0.7 }}>({filterCounts[f]})</span>
            )}
          </button>
        ))}
        {customerOptions.length > 0 && (
          <select className="select" aria-label="Filter by customer" value={customerFilter}
                  onChange={e => setCustomerFilter(e.target.value)}
                  style={{ marginLeft: 'auto', maxWidth: 240 }}>
            <option value="">All customers</option>
            {customerOptions.map(([k, label]) => <option key={k} value={k}>{label}</option>)}
            <option value="none">No customer</option>
          </select>
        )}
      </div>

      {loadStatus === 'error' && <LoadError what="projects" error={loadError} onRetry={refetch} />}
      {visible.length === 0 ? (
        projects.length === 0 ? (
          <ListState status={loadStatus} what="projects" empty={
            <Empty
              icon={Icons.layers}
              title="No projects yet — create one to start batching parts."
            />} />
        ) : (
          <div style={{ padding: '40px 0', textAlign: 'center', color: 'var(--text-4)', fontSize: 13 }}>
            No {filter === 'all' ? '' : `${filter} `}projects{customerFilter ? ' for this customer' : ''}
          </div>
        )
      ) : (
        <div style={{
          display: 'grid',
          gridTemplateColumns: 'repeat(auto-fill, minmax(220px, 1fr))',
          gap: 16,
        }}>
          {visible.map(p => (
            <ProjectCard
              key={p.id}
              project={p}
              onOpen={() => navigate(`/projects/${p.id}`)}
              onEdit={() => navigate(`/projects/${p.id}/edit`)}
              onDelete={() => void handleDelete(p.id)}
              onGenerate={() => handleGenerate(p.id)}
            />
          ))}
        </div>
      )}
    </div>
  );
}
