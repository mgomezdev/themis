import { useCallback, useEffect, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { closeoutSnapshotUrl } from '../api/queue';
import { createProjectFromHeld, listProjectFailures, resolveHeldParts, type ProjectFailure, type ProjectItem } from '../api/projects';
import type { ProjectId, ProjectItemId } from '../api/ids';

const RESOLUTION: Record<string, string> = {
  requeued: 'Back in the queue', held: 'Held', reprinted: 'Reprinted', dropped: 'Dropped', moved: 'Moved',
};

/**
 * A project's failure log (BIZ-364): every reported failure with its printer and time and what happened to the failed parts,
 * plus the parts held after failing on too many printers, each with Reprint / Drop — or, picked together, turned into a new
 * project (BIZ-353).
 */
export function FailureLogCard({ projectId, items, onChanged }: {
  projectId: ProjectId;
  items: ProjectItem[];
  onChanged?: () => void;
}) {
  const [log, setLog] = useState<ProjectFailure[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<ProjectItemId | null>(null);
  const [unpicked, setUnpicked] = useState<Set<ProjectItemId>>(new Set());   // held items left out of "New project" (all picked by default)
  const [creating, setCreating] = useState(false);
  const navigate = useNavigate();

  const load = useCallback(() => {
    listProjectFailures(projectId).then(l => setLog(Array.isArray(l) ? l : [])).catch(e => setError(String(e)));
  }, [projectId]);
  useEffect(load, [load]);

  const held = items.filter(i => (i.quantity_held ?? 0) > 0);
  if (log.length === 0 && held.length === 0) return null;

  async function act(itemId: ProjectItemId, action: 'reprint' | 'drop') {
    setBusy(itemId);
    setError(null);
    try { await resolveHeldParts(projectId, itemId, action); load(); onChanged?.(); }
    catch (e) { setError(e instanceof Error ? e.message : String(e)); }
    finally { setBusy(null); }
  }

  const picked = held.filter(i => !unpicked.has(i.id));
  async function toProject() {
    setCreating(true);
    setError(null);
    try {
      const created = await createProjectFromHeld(picked.map(i => ({ project_id: projectId, item_id: i.id })));
      onChanged?.();
      navigate(`/projects/${created.id}`);
    } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
    finally { setCreating(false); }
  }

  return (
    <div className="card" style={{ padding: 20 }} data-testid="failure-log">
      <div style={{ fontSize: 15, fontWeight: 600, marginBottom: 12 }}>Failures</div>
      {error && <div style={{ color: 'var(--err)', fontSize: 13, marginBottom: 8 }}>{error}</div>}
      {held.length > 0 && (
        <div className="col gap-2" style={{ marginBottom: 14 }}>
          {held.map(i => (
            <div key={i.id} className="row gap-2 small">
              <input type="checkbox" aria-label={`Include ${i.file_name ?? "unnamed file"} (item #${i.id}) in a new project`} checked={!unpicked.has(i.id)}
                     onChange={e => setUnpicked(u => { const n = new Set(u); if (e.target.checked) n.delete(i.id); else n.add(i.id); return n; })} />
              <span className="pill warn">Held</span>
              <span className="grow">{i.file_name} × {i.quantity_held}: failed on too many printers</span>
              <button className="btn sm" disabled={busy === i.id || creating} onClick={() => void act(i.id, 'reprint')}>Reprint</button>
              <button className="btn ghost sm" disabled={busy === i.id || creating} onClick={() => void act(i.id, 'drop')}>Drop</button>
            </div>
          ))}
          <div className="row gap-2 small">
            <span className="grow muted">Or make the picked held parts their own project, to fix and reprint as a unit.</span>
            <button className="btn sm" disabled={creating || picked.length === 0} onClick={() => void toProject()}>
              New project from held parts
            </button>
          </div>
        </div>
      )}
      {log.length > 0 && (
        <div style={{ display: 'grid', gridTemplateColumns: '1fr 60px 140px 160px 130px', gap: 6, fontSize: 13 }}>
          <span className="tag-key">Part</span><span className="tag-key">Failed</span><span className="tag-key">Printer</span>
          <span className="tag-key">When</span><span className="tag-key">Status</span>
          {log.map(e => (
            <FailureRow key={e.id} entry={e} />
          ))}
        </div>
      )}
    </div>
  );
}

function FailureRow({ entry: e }: { entry: ProjectFailure }) {
  return (
    <>
      <span>{e.file_name ?? `Item ${e.project_item_id}`}</span>
      <span>{e.quantity_failed}</span>
      <span>{e.printer_name ?? (e.printer_id != null ? `Printer ${e.printer_id}` : '—')}</span>
      <span className="muted">{e.created_at ? new Date(e.created_at).toLocaleString() : '—'}</span>
      <span>
        <span>{e.resolution ? (RESOLUTION[e.resolution] ?? e.resolution) : '—'}</span>
        {e.moved_to_project_id != null && (   /* BIZ-353: the project the held parts went to */
          <>{' · '}<Link to={`/projects/${e.moved_to_project_id}`} className="small">Project #{e.moved_to_project_id}</Link></>
        )}
        {e.snapshot && (   /* BIZ-404: the plate as closed out, failures in red */
          <>{' · '}<a href={closeoutSnapshotUrl(e.job_id)} target="_blank" rel="noreferrer" className="small">Plate</a></>
        )}
      </span>
    </>
  );
}
