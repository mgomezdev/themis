import { apiFetch } from './client';
import { detailOfBody } from '../lib/jsonBody';
import type { Refine, Schemas } from './schemaTypes';

type CatalogMetadata = { creator?: { name: string } | null; license_code?: string | null; size_bytes?: number | null };
export type LibrarySource = Schemas['SourceOut'];
// `metadata` is free-form in the OpenAPI schema, so it is narrowed to the keys the UI reads.
export type CatalogEntry = Refine<Schemas['CatalogEntryOut'], { metadata: CatalogMetadata }>;
async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await apiFetch(path, init);
  if (!response.ok) {
    const body: unknown = await response.json().catch(() => ({}));
    throw new Error(detailOfBody(body) ?? 'Library source request failed');
  }
  return response.json() as Promise<T>;
}
export const fetchSources = () => request<Schemas['SourcesOut']>('/api/v1/library/sources');
export const fetchCatalog = (offset = 0) => request<Refine<Schemas['CatalogListOut'], { items: CatalogEntry[] }>>(`/api/v1/library/entries?limit=100&offset=${offset}`);
export const syncSource = (id: string) => request<Schemas['SyncOut']>(`/api/v1/library/sources/${encodeURIComponent(id)}/sync`, { method: 'POST' });

export type Materialization = Schemas['MaterializationOut'];
export const materializeEntry = (id: string) => request<Materialization>(`/api/v1/library/entries/${encodeURIComponent(id)}/materialize`, { method: 'POST' });

export type FileSourceOrigin = Refine<Schemas['FileSourceOriginOut'], { metadata: CatalogEntry['metadata'] }>;
export const fetchFileOrigin = (id: number) => request<{ origin: FileSourceOrigin | null }>(`/api/v1/library/files/${id}/origin`);
