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
