import { useEffect, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { createProjectFromHeld, listHeldParts, type HeldPart } from '../api/projects';

const key = (h: HeldPart) => `${h.project_id}:${h.item_id}`;

/**
 * BIZ-353: parts held for review (failed on too many printers) from every project, in one place. Pick any mix, across projects,
 * and turn them into one new project to fix and reprint as a unit; it opens in the Builder. Hidden while nothing is held.
 */
export function HeldPartsCard({ onCreated }: { onCreated?: () => void }) {
  const [held, setHeld] = useState<HeldPart[] | null>(null);
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [name, setName] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const navigate = useNavigate();

  useEffect(() => {
    listHeldParts().then(setHeld).catch(e => setError(e instanceof Error ? e.message : String(e)));
  }, []);

  if (!error && (held === null || held.length === 0)) return null;
  const rows = held ?? [];
  const chosen = rows.filter(h => picked.has(key(h)));
  const projects = new Set(chosen.map(h => h.project_id)).size;
  const parts = chosen.reduce((n, h) => n + h.quantity_held, 0);

  function toggle(h: HeldPart, on: boolean) {
    setPicked(prev => { const n = new Set(prev); if (on) n.add(key(h)); else n.delete(key(h)); return n; });
  }

  async function create() {
    setBusy(true);
    setError(null);
    try {
      const created = await createProjectFromHeld(chosen.map(h => ({ project_id: h.project_id, item_id: h.item_id })), name.trim() || null);
      onCreated?.();
      navigate(`/projects/${created.id}/edit`);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setBusy(false);
      // a part may have been released elsewhere since the list loaded: show what is held now
      listHeldParts().then(now => {
        setHeld(now);
        setPicked(prev => new Set([...prev].filter(k => now.some(h => key(h) === k))));
      }).catch(() => {});
    }
  }

  return (
    <section className="card" style={{ padding: 16 }} data-testid="held-parts" aria-labelledby="held-parts-title">
      <div className="row" style={{ justifyContent: 'space-between', alignItems: 'baseline', gap: 12, marginBottom: 10 }}>
        <h2 id="held-parts-title" style={{ margin: 0, fontSize: 15, fontWeight: 600 }}>Held for review</h2>
        <span className="muted small">Failed on too many printers. Pick parts from any projects to fix and reprint them together.</span>
      </div>
      {error && <div role="alert" style={{ color: 'var(--err)', fontSize: 13, marginBottom: 8 }}>{error}</div>}
      {rows.length > 0 && (
        <>
          <div className="col gap-2">
            {rows.map(h => (
              <div key={key(h)} className="row gap-2 small" data-testid={`held-${h.project_id}-${h.item_id}`}>
                <input type="checkbox" id={`held-pick-${key(h)}`} checked={picked.has(key(h))} disabled={busy}
                       aria-label={`Pick ${h.file_name} × ${h.quantity_held} from ${h.project_name}`} onChange={e => toggle(h, e.target.checked)} />
                <label htmlFor={`held-pick-${key(h)}`} className="grow" style={{ cursor: 'pointer' }}>
                  {h.file_name} × {h.quantity_held}
                </label>
                <Link to={`/projects/${h.project_id}`} className="muted">{h.project_name}</Link>
                {h.customer && <span className="pill">{h.customer}</span>}
              </div>
            ))}
          </div>
          <div className="row gap-2" style={{ marginTop: 12 }}>
            <input className="input grow" value={name} disabled={busy} aria-label="Name of the new project"
                   placeholder={projects > 1 ? `Held parts from ${projects} projects` : 'Name (optional)'}
                   onChange={e => setName(e.target.value)} />
            <button className="btn primary sm" disabled={busy || chosen.length === 0} onClick={() => void create()}>
              {busy ? 'Creating…' : chosen.length === 0 ? 'New project from picked parts'
                : `New project from ${parts} ${parts === 1 ? 'part' : 'parts'}`}
            </button>
          </div>
        </>
      )}
    </section>
  );
}
