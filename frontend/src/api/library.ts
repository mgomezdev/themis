import { useEffect, useState } from 'react';
import { apiFetch } from './client';
import { usePlugins } from './plugins';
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
const SYNC_EVENT = 'themis:library-sync';
const announceSync = () => { window.dispatchEvent(new Event(SYNC_EVENT)); };
/** Tells every `useLibrarySources` when the sync starts and when it settles, so the status chips follow the button. */
export async function syncSource(id: string): Promise<Schemas['SyncOut']> {
  const result = request<Schemas['SyncOut']>(`/api/v1/library/sources/${encodeURIComponent(id)}/sync`, { method: 'POST' });
  announceSync();
  try { return await result; } finally { announceSync(); }
}

export type Materialization = Schemas['MaterializationOut'];
export const materializeEntry = (id: string) => request<Materialization>(`/api/v1/library/entries/${encodeURIComponent(id)}/materialize`, { method: 'POST' });

export type FileSourceOrigin = Refine<Schemas['FileSourceOriginOut'], { metadata: CatalogEntry['metadata'] }>;
export const fetchFileOrigin = (id: number) => request<{ origin: FileSourceOrigin | null }>(`/api/v1/library/files/${id}/origin`);

const LIBRARY_SOURCE = 'library.source';
const SOURCES_POLL_MS = 30_000;
const SYNCING_POLL_MS = 5_000;

export type SourceTone = 'success' | 'syncing' | 'fail' | 'setup' | 'never';

/** A running sync wins over the previous run's error: that error is being retried right now. */
export function sourceTone(source: LibrarySource): SourceTone {
  if (!source.active) return 'setup';
  if (source.syncing) return 'syncing';
  if (source.error) return 'fail';
  return source.last_sync_at ? 'success' : 'never';
}

/** The enabled library sources and their sync health, polled (faster while one is syncing) and re-read at once when the
 *  plugin list changes or a sync is started here. Asks the server nothing while
 *  no source plugin is enabled; keeps the last-known answer when a poll fails. */
export function useLibrarySources(): LibrarySource[] {
  const { plugins } = usePlugins();
  const enabled = plugins.some(p => p.enabled && p.provides.some(c => c.capability === LIBRARY_SOURCE));
  const [sources, setSources] = useState<LibrarySource[]>([]);
  const [syncs, setSyncs] = useState(0);
  useEffect(() => {
    const onSync = () => setSyncs(n => n + 1);
    window.addEventListener(SYNC_EVENT, onSync);
    return () => window.removeEventListener(SYNC_EVENT, onSync);
  }, []);
  useEffect(() => {
    if (!enabled) { setSources([]); return; }
    let alive = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let wait = SOURCES_POLL_MS;
    let justSynced = syncs > 0;
    const poll = async () => {
      try {
        const next = (await fetchSources()).sources.filter(s => s.enabled);
        if (!alive) return;
        setSources(next);
        // Right after a sync event the server may not show the sync yet, so look again soon either way.
        wait = justSynced || next.some(s => s.syncing) ? SYNCING_POLL_MS : SOURCES_POLL_MS;
        justSynced = false;
      } catch { /* keep the last-known status */ }
      if (alive) timer = setTimeout(() => void poll(), wait);
    };
    void poll();
    return () => { alive = false; clearTimeout(timer); };
  }, [enabled, plugins, syncs]);
  return sources;
}
