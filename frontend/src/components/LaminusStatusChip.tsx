import { useLaminusStatus } from '../api/orca';
import { StatusChip } from './StatusChip';

const DOT_COLORS: Record<string, string> = {
  online: 'var(--ok)',
  building: 'var(--warn)',
  offline: 'var(--err)',
  unconfigured: 'var(--idle)',
};

function relativeTime(ts: number | null): string {
  if (!ts) return 'never';
  const secs = Math.floor(Date.now() / 1000 - ts);
  if (secs < 60) return `${secs}s ago`;
  if (secs < 3600) return `${Math.floor(secs / 60)}m ago`;
  return `${Math.floor(secs / 3600)}h ago`;
}

export function LaminusStatusChip() {
  const { data } = useLaminusStatus();

  if (!data || !data.laminus_configured) return null;

  const status = data.status ?? 'offline';
  const dotColor = DOT_COLORS[status] ?? 'var(--idle)';

  return (
    <StatusChip dotColor={dotColor} glow={status === 'online'} name="Laminus" status={status}
      details={
        <>
          {data.catalog_counts ? (
            <>
              <div>{data.catalog_counts.machine} machines</div>
              <div>{data.catalog_counts.process} processes</div>
              <div>{data.catalog_counts.filament} filaments</div>
            </>
          ) : (
            <div>Catalog not loaded</div>
          )}
          <div style={{ marginTop: 4 }}>Fetched: {relativeTime(data.fetched_at)}</div>
        </>
      } />
  );
}
