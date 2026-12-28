import type { Counts } from '../lib/partCounts';

/** The Qty / Pending / In progress / Done cells of a part row. A zero is muted so the live numbers stand out. */
export function PartCounts({ counts, failed = 0, held = 0 }: { counts: Counts; failed?: number; held?: number }) {
  const cell = (label: string, id: string, n: number, color: string, note?: React.ReactNode) => (
    <span className="project-item-count" data-label={label} data-testid={id}
          style={{ fontSize: 13, color: n > 0 ? color : 'var(--text-4)' }}>
      {n}{note}
    </span>
  );
  return (
    <>
      {cell('Qty', 'qty', counts.quantity, 'var(--text-1)')}
      {cell('Pending', 'pending', counts.pending, 'var(--text-1)', (failed > 0 || held > 0) && (
        <span className="tiny" style={{ display: 'block' }}>
          {failed > 0 && <span className="text-err">{failed} failed </span>}
          {held > 0 && <span className="text-warn">{held} held</span>}
        </span>
      ))}
      {cell('In progress', 'in-progress', counts.inProgress, 'var(--accent)')}
      {cell('Done', 'done', counts.done, 'var(--ok)')}
    </>
  );
}
