// Job detail: the two fields an operator edits in place, the earliest start and the filament cost.
import { useState } from 'react';
import { setJobCost, setJobSchedule, type ApiJobDetails } from '../../api/queue';
import { startsIn, toLocalInput, fromLocalInput } from '../../lib/schedule';

export function StartTimeCard({ job, onSaved }: { job: ApiJobDetails; onSaved: (notBefore: string | null) => void }) {
  const [input, setInput] = useState(() => toLocalInput(job.not_before));
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function save(value: string) {
    if (saving) return;
    setSaving(true);
    setError(null);
    try {
      const updated = await setJobSchedule(job.id, fromLocalInput(value));
      onSaved(updated.not_before);
      setInput(toLocalInput(updated.not_before));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));   // inline: don't blank the page over a 409 race
    } finally {
      setSaving(false);
    }
  }

  if (job.status !== 'queued' && job.status !== 'blocked') return null;
  const when = startsIn(job.not_before);
  return (
    <div className="card jd-card" data-testid="start-time-card">
      <div className="jd-card-title">Start time</div>
      <div className="row gap-2 wrap">
        <input type="datetime-local" className="input jd-input-wide" aria-label="Earliest start"
               value={input} onChange={e => setInput(e.target.value)} />
        <button className="btn sm" disabled={saving} onClick={() => void save(input)}>{saving ? 'Saving…' : 'Save'}</button>
        {job.not_before && (
          <button className="btn ghost sm" disabled={saving} onClick={() => void save('')}>Start as soon as possible</button>
        )}
      </div>
      {error && <div className="small text-err jd-note" role="alert">{error}</div>}
      <div className="tiny muted jd-note">
        {when
          ? `The queue won't start this job ${when} (${new Date(job.not_before!).toLocaleString()}); jobs behind it can still run.`
          : 'No earliest start: the job runs as soon as a compatible printer is free (and taking queue work under its availability schedule).'}
      </div>
    </div>
  );
}

export function CostCard({ job, onSaved, onError }: {
  job: ApiJobDetails; onSaved: (cost: number | null) => void; onError: (message: string) => void;
}) {
  const [input, setInput] = useState(() => (job.filament_cost != null ? String(job.filament_cost) : ''));
  const [saving, setSaving] = useState(false);

  async function save() {
    if (saving) return;
    setSaving(true);
    try {
      const updated = await setJobCost(job.id, input.trim() ? Number(input) : null);
      onSaved(updated.filament_cost);
    } catch (e) {
      onError(`Failed to save cost: ${e instanceof Error ? e.message : String(e)}`);
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="card jd-card">
      <div className="jd-card-title">Filament cost</div>
      <div className="row gap-2">
        <input type="number" min="0" step="0.01" className="input jd-input-narrow" placeholder="0.00"
               value={input} onChange={e => setInput(e.target.value)} />
        <button className="btn sm" disabled={saving} onClick={() => void save()}>{saving ? 'Saving…' : 'Save'}</button>
      </div>
      <div className="tiny muted jd-note">Manually entered cost of the filament used, for profit/loss reporting.</div>
    </div>
  );
}
