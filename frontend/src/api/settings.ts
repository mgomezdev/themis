import { api, apiFetch, makeRequest, statusAndText, uploadForm } from './client';
import type { RequestSchemas, Schemas } from './schemaTypes';

const BASE = '/api/v1/settings';

const webhookRequest = makeRequest(e => new Error(`${e.status} ${e.statusText}`));

export type WebhookConfig = Schemas['WebhookConfigOut'];

// The secret never round-trips from the backend (see backend-review.md "Secrets").
// Omit `secret` to leave it unchanged, "" to clear it, or a new value to set it.
export type WebhookConfigUpdate = RequestSchemas['WebhookConfigIn'];

export async function getWebhookConfig(): Promise<WebhookConfig> {
  return webhookRequest(api.GET('/api/v1/settings/webhook'));
}

export async function saveWebhookConfig(cfg: WebhookConfigUpdate): Promise<WebhookConfig> {
  return webhookRequest(api.PUT('/api/v1/settings/webhook', { body: cfg }));
}

export type FleetImportReport = Schemas['FleetImportReport'];

export async function downloadFleetBackup(): Promise<void> {
  const resp = await apiFetch(`${BASE}/fleet-backup`);
  if (!resp.ok) {
    const text = await resp.text().catch(() => resp.statusText);
    throw new Error(`${resp.status} ${text}`);
  }
  const blob = await resp.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = 'themis-fleet-backup.json';
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(url);
}

export async function importFleetBackup(file: File): Promise<FleetImportReport> {
  const form = new FormData();
  form.append('file', file);
  return uploadForm(`${BASE}/fleet-import`, form, statusAndText);
}

// ---- BIZ-415: full backup / restore -------------------------------------------------------------------------------------

export type Backups = Schemas['BackupsOut'];
export type BackupConfig = Schemas['BackupConfigOut'];
export type BackupConfigUpdate = RequestSchemas['BackupConfigIn'];
export type BackupManifest = Schemas['BackupManifestOut'];
export type RestoreStaged = Schemas['RestoreStagedOut'];

const backupRequest = makeRequest(statusAndText);

export function getBackups(): Promise<Backups> {
  return backupRequest(api.GET('/api/v1/backups'));
}

export function saveBackupConfig(body: BackupConfigUpdate): Promise<BackupConfig> {
  return backupRequest(api.PUT('/api/v1/backups/config', { body }));
}

export function runBackupNow(): Promise<BackupManifest> {
  return backupRequest(api.POST('/api/v1/backups/run'));
}

export function cancelRestore(): Promise<void> {
  return backupRequest(api.DELETE('/api/v1/backups/restore'));
}

export async function downloadFullBackup(opts: { includeLibrary: boolean; includeCredentials: boolean; maxFileMb: number }): Promise<void> {
  const q = new URLSearchParams({ include_library: String(opts.includeLibrary), include_credentials: String(opts.includeCredentials),
                                  max_file_mb: String(opts.maxFileMb) });
  const resp = await apiFetch(`/api/v1/backups/archive?${q.toString()}`);
  if (!resp.ok) {
    const text = await resp.text().catch(() => resp.statusText);
    throw new Error(`${resp.status} ${text}`);
  }
  const name = /filename="?([^";]+)"?/.exec(resp.headers.get('content-disposition') ?? '')?.[1] ?? 'themis-backup.zip';
  const url = URL.createObjectURL(await resp.blob());
  const a = document.createElement('a');
  a.href = url;
  a.download = name;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(url);
}

export async function stageRestore(file: File): Promise<RestoreStaged> {
  const form = new FormData();
  form.append('file', file);
  return uploadForm('/api/v1/backups/restore', form, statusAndText);
}
