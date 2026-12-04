import { api, makeRequest } from './client';
import type { Refine, Schemas } from './schemaTypes';
import { typedPluginRequest, updatePlugin } from './plugins';

export type SyncOk = Schemas['CatalogSyncedOut'];

export type PrinterPendingEntry = Schemas['PendingPrinterRemapOut'];
export type JobPendingEntry = Schemas['PendingJobRemapOut'];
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

const request = makeRequest(e => new Error(`${e.status}`));
const confirmRequest = makeRequest(e => (e.status === 409
  ? Object.assign(new Error('sync_superseded'), { status: 409 })
  : new Error(`${e.status}`)));

export async function refreshCatalog(): Promise<SyncResponse> {
  return request(api.POST('/api/v1/laminus/catalog/refresh'));
}

export async function rescanCatalog(): Promise<SyncResponse> {
  return request(api.POST('/api/v1/laminus/catalog/rescan'));
}

export async function confirmRemap(syncId: string, resolutions: Resolutions): Promise<ConfirmResult> {
  return confirmRequest(api.POST('/api/v1/laminus/catalog/confirm-remap', { body: { sync_id: syncId, resolutions } }));
}

/** BIZ-385: how the Laminus plugin rewrites a setting an uploaded 3MF carries (e.g. a Bambu value Orca rejects). */
export type TranslationRule = Schemas['TranslationRule'];
export type TranslationRules = Schemas['TranslationRulesOut'];
/** One rewrite the provider will make to a file's own settings (`GET /files/{id}/setting-translations`). */
export type SettingTranslation = Schemas['SettingTranslationOut'];

export async function fetchTranslationRules(): Promise<TranslationRules> {
  return typedPluginRequest(api.GET('/api/v1/plugins/laminus/translation-rules'));
}

/** Save the whole list (it replaces the shipped defaults); `null` goes back to the defaults. */
export async function saveTranslationRules(rules: TranslationRule[] | null): Promise<void> {
  await updatePlugin('laminus', { settings: { translation_rules: rules } });
}
