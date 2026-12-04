import { useState } from 'react';
import { useProjects, type ProjectTarget } from '../api/projects';
import { asProjectId } from '../api/ids';

/** Pick a project (existing or new) and a quantity for `fileName`; `onConfirm` does the work and may throw. */
export function AddToProjectDialog({ fileName, onClose, onConfirm }: {
  fileName: string;
  onClose: () => void;
  onConfirm: (target: ProjectTarget, quantity: number) => Promise<void>;
}) {
  const { projects } = useProjects();
  const [mode, setMode] = useState<'existing' | 'new'>('existing');
  const [projectId, setProjectId] = useState<number | ''>('');
  const [name, setName] = useState('');
  const [quantity, setQuantity] = useState(1);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  const effectiveMode = projects.length === 0 ? 'new' : mode;
  const valid = quantity >= 1 && (effectiveMode === 'new' ? name.trim() !== '' : projectId !== '');

  async function submit() {
    if (!valid) return;
    setBusy(true);
    setError('');
    try {
      await onConfirm(effectiveMode === 'new' ? { kind: 'new', name } : { kind: 'existing', projectId: asProjectId(Number(projectId)) }, quantity);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setBusy(false);
    }
  }

  return (
    <div onClick={() => { if (!busy) onClose(); }} style={{
      position: 'fixed', inset: 0, background: 'var(--scrim)', backdropFilter: 'blur(4px)',
      zIndex: 100, display: 'grid', placeItems: 'center', padding: 24,
    }}>
      <div onClick={e => e.stopPropagation()} className="card" role="dialog" aria-label="Add to project"
           style={{ width: 'min(460px, 100%)', padding: 20, borderColor: 'var(--border-3)' }}>
        <div className="fw-600">Add to project</div>
        <div className="tiny muted" style={{ marginBottom: 12 }}>
          {fileName} is copied into the library (folder /From Printers) and added to the project.
        </div>
        <div className="col gap-2">
          {projects.length > 0 && (
            <label className="row gap-2 small" style={{ alignItems: 'center' }}>
              <input type="radio" name="target" checked={effectiveMode === 'existing'} onChange={() => setMode('existing')} />
              Existing project
              <select className="input" aria-label="Project" value={projectId} disabled={effectiveMode !== 'existing'}
                      onChange={e => setProjectId(e.target.value === '' ? '' : Number(e.target.value))}>
                <option value="">Choose…</option>
                {projects.map(p => <option key={p.id} value={p.id}>{p.name}</option>)}
              </select>
            </label>
          )}
          <label className="row gap-2 small" style={{ alignItems: 'center' }}>
            <input type="radio" name="target" checked={effectiveMode === 'new'} onChange={() => setMode('new')} />
            New project
            <input className="input" aria-label="New project name" placeholder="Project name" value={name}
                   disabled={effectiveMode !== 'new'} onChange={e => setName(e.target.value)} />
          </label>
          <label className="row gap-2 small" style={{ alignItems: 'center' }}>
            Quantity
            <input className="input" type="number" min={1} aria-label="Quantity" style={{ width: 80 }} value={quantity}
                   onChange={e => setQuantity(Math.max(0, Math.floor(Number(e.target.value) || 0)))} />
          </label>
        </div>
        {error && <div role="alert" style={{ color: 'var(--err)', fontSize: 13, marginTop: 8 }}>{error}</div>}
        <div className="row gap-2" style={{ justifyContent: 'flex-end', marginTop: 16 }}>
          <button className="btn ghost sm" onClick={onClose} disabled={busy}>Cancel</button>
          <button className="btn sm primary" onClick={() => void submit()} disabled={busy || !valid}>
            {busy ? 'Adding…' : 'Add'}
          </button>
        </div>
      </div>
    </div>
  );
}
