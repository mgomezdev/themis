import { apiFetch } from './client';
import type { Refine, Schemas } from './schemaTypes';

export type SyncOk = Schemas['CatalogSyncedOut'];

// `options_kind` is a plain string in the OpenAPI schema; the backend only emits these values.
export type PrinterPendingEntry = Refine<Schemas['PendingPrinterRemapOut'], { options_kind: 'machine' | 'filament' }>;
export type JobPendingEntry = Refine<Schemas['PendingJobRemapOut'], { options_kind: 'process' | 'filament' }>;
export type InventoryPendingEntry = Schemas['PendingInventoryRemapOut'];

export type PendingRemaps = Refine<Schemas['CatalogPendingOut'], {
  pending: { printers: PrinterPendingEntry[]; jobs: JobPendingEntry[]; inventory_filaments: InventoryPendingEntry[] };
}>;

export type SyncResponse = SyncOk | PendingRemaps;

export interface ProfileResolution {
  field: string;
  stale_value: string;
  new_value: string | null;
}

export interface InventoryResolution {
  printer_preset: string;
  stale_name: string;
  new_name: string | null;
  affected_filament_ids: (number | string)[];
}

export interface Resolutions {
  printers: ProfileResolution[];
  jobs: ProfileResolution[];
  inventory_filaments: InventoryResolution[];
}

export type ConfirmResult = Schemas['RemapConfirmedOut'];

/** How many references a confirmed remap rewrote, whatever they were (printers, jobs, inventory materials). */
export const appliedRemapTotal = (r: ConfirmResult): number => r.applied.printers + r.applied.jobs + r.applied.inventory_filaments;

export async function refreshCatalog(): Promise<SyncResponse> {
  const r = await apiFetch('/api/v1/laminus/catalog/refresh', { method: 'POST' });
  if (!r.ok) throw new Error(`${r.status}`);
  return r.json();
}

export async function rescanCatalog(): Promise<SyncResponse> {
  const r = await apiFetch('/api/v1/laminus/catalog/rescan', { method: 'POST' });
  if (!r.ok) throw new Error(`${r.status}`);
  return r.json();
}

export async function confirmRemap(syncId: string, resolutions: Resolutions): Promise<ConfirmResult> {
  const r = await apiFetch('/api/v1/laminus/catalog/confirm-remap', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ sync_id: syncId, resolutions }),
  });
  if (r.status === 409) throw Object.assign(new Error('sync_superseded'), { status: 409 });
  if (!r.ok) throw new Error(`${r.status}`);
  return r.json();
}
