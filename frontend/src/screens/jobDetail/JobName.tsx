// The job's name in the detail header: click Rename to edit it; saving it empty goes back to the default.
import { useState } from 'react';
import { setJobName, type ApiJobDetails } from '../../api/queue';
import { plateLabel } from '../../lib/plateLabel';

export function JobName({ job, onSaved }: { job: ApiJobDetails; onSaved: (name: string | null) => void }) {
  const [draft, setDraft] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  if (draft === null) {
    return (
      <>
        {plateLabel(job)}
        <button className="btn ghost sm jd-inline-link" onClick={() => { setDraft(job.name ?? ''); setError(null); }}>Rename</button>
      </>
    );
  }

  async function save(e: React.FormEvent) {
    e.preventDefault();
    if (busy || draft === null) return;
    setBusy(true);
    setError(null);
    try {
      onSaved((await setJobName(job.id, draft.trim() || null)).name);
      setDraft(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="row gap-2 wrap" onSubmit={e => void save(e)}>
      <input className="input" aria-label="Job name" autoFocus maxLength={120} value={draft} placeholder={plateLabel({ ...job, name: null })}
             onChange={e => setDraft(e.target.value)} onKeyDown={e => { if (e.key === 'Escape') setDraft(null); }} />
      <button className="btn primary sm" type="submit" disabled={busy}>Save</button>
      <button className="btn ghost sm" type="button" disabled={busy} onClick={() => setDraft(null)}>Cancel</button>
      {error && <span role="alert" className="small text-err">{error}</span>}
    </form>
  );
}
