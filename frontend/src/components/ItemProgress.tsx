import { Progress } from './ui';
import type { ItemCounts } from '../lib/progress';

/** "X of Y items done", a bar, and failed / held counts when there are any. A dash for a project with no items yet. */
export function ItemProgress({ p, large }: { p: ItemCounts; large?: boolean }) {
  if (p.items_total === 0) {
    const total = p.jobs_total ?? 0, done = p.jobs_complete ?? 0;
    if (total === 0) return <span className="muted">—</span>;
    return (
      <div data-testid="item-progress">
        <div className="small muted">{done} of {total} jobs done</div>
        <Progress value={(done / total) * 100} tone={done === total ? 'ok' : undefined} large={large} />
      </div>
    );
  }
  const done = p.items_complete === p.items_total;
  return (
    <div data-testid="item-progress">
      <div className="small muted">{p.items_complete} of {p.items_total} items done</div>
      <Progress value={p.items_percent ?? 0} tone={done ? 'ok' : p.items_failed > 0 || p.items_held > 0 ? 'warn' : undefined} large={large} />
      {(p.items_failed > 0 || p.items_held > 0) && (
        <div className="small" style={{ marginTop: 2 }}>
          {p.items_failed > 0 && <span className="text-err">{p.items_failed} failed</span>}
          {p.items_failed > 0 && p.items_held > 0 && <span className="muted"> · </span>}
          {p.items_held > 0 && <span className="text-warn">{p.items_held} held</span>}
        </div>
      )}
    </div>
  );
}
