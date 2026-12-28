// A finished job on the Queue: the live queue drops these, so they come from job history.
import { Link } from 'react-router-dom';
import { OutcomeCell } from '../../components/JobResults';
import { StatusPill } from '../../components/ui';
import { plateLabel } from '../../lib/plateLabel';
import type { ApiHistoryJob } from '../../api/queue';
import type { StatusKey } from '../../data/types';

export function FinishedJobCard({ job: j, busy, onReport }: { job: ApiHistoryJob; busy: boolean; onReport: () => void }) {
  const finished = j.completed_at ?? j.updated_at;
  return (
    <div className="card finished-job" data-testid={`finished-job-${j.id}`}>
      <div className="finished-job-text">
        <div className="row gap-2 wrap">
          <Link to={`/jobs/${j.id}`} className="history-job">{plateLabel(j)}</Link>
          <StatusPill status={j.status as StatusKey} />
        </div>
        <div className="tiny muted">
          {[j.project_name, j.file_name, j.printer_name, new Date(finished).toLocaleString(undefined,
            { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })].filter(Boolean).join(' · ')}
        </div>
      </div>
      <OutcomeCell job={j} busy={busy} onReport={onReport} />
    </div>
  );
}
