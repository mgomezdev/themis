import { StatusChip } from './StatusChip';
import { CAP, syncTone, useInventory, useSyncStatus, type SyncTone } from '../api/inventory';

const DOT_COLORS: Record<SyncTone, string> = {
  success: 'var(--ok)',
  stale: 'var(--warn)',
  fail: 'var(--err)',
  disconnected: 'var(--err)',
};

const STATUS_LABEL: Record<SyncTone, string> = {
  success: 'synced',
  stale: 'stale',
  fail: 'sync failing',
  disconnected: 'unreachable',
};

/** Sidebar chip for the active inventory provider. Hidden with no provider; a provider that lives elsewhere (REMOTE) also
 *  shows its sync health and turns red while it is unreachable. */
export function InventoryStatusChip() {
  const inventory = useInventory();
  const { status } = useSyncStatus(!!inventory.plugin);

  if (!inventory.plugin || !status) return null;

  const remote = inventory.has(CAP.REMOTE);
  const tone: SyncTone = remote ? syncTone(status) : 'success';
  const dotColor = DOT_COLORS[tone];
  const name = inventory.plugin.ui.nav_label || inventory.plugin.name;

  return (
    <StatusChip data-testid="inventory-chip" data-tone={tone} dotColor={dotColor} glow={tone === 'success'} name={name}
      status={`${remote ? STATUS_LABEL[tone] : 'ready'}${status.pending_count > 0 ? ` · ${status.pending_count} queued` : ''}`}
      title={!remote ? `${name} inventory` : status.last_sync_at
        ? `Last successful sync: ${new Date(status.last_sync_at).toLocaleString()}`
        : `${name} has never synced successfully`}
      details={remote && (
        <>
          <div>Last successful sync: {status.last_sync_at ? new Date(status.last_sync_at).toLocaleString() : 'never'}</div>
          {status.disconnected_since && <div style={{ color: 'var(--err)', marginTop: 4 }}>Unreachable since {new Date(status.disconnected_since).toLocaleString()}</div>}
          {status.pending_count > 0 && <div style={{ marginTop: 4 }}>{status.pending_count} weight update{status.pending_count === 1 ? '' : 's'} waiting for the provider</div>}
          {status.last_error && (
            <div style={{ color: 'var(--err)', marginTop: 4 }}>
              {status.last_error_code ? `[${status.last_error_code}] ` : ''}{status.last_error}
            </div>
          )}
        </>
      )} />
  );
}
