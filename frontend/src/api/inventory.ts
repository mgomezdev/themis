import { useCallback, useEffect, useMemo, useState } from 'react';
import { api, makeRequest } from './client';
import type { Refine, RequestSchemas, Schemas } from './schemaTypes';
import { featuresOf, useCapabilityProvider, type PluginSummary } from './plugins';
import { slotBinding, type LoadedFilament } from './printers';
import { UNKNOWN_DOT_COLOR } from '../data/helpers';

export const INVENTORY_CAPABILITY = 'inventory.filament';

/** Capability names an inventory provider can declare (see docs/provider-interfaces.md). */
export const CAP = {
  TRACKS_WEIGHT: 'TRACKS_WEIGHT', WRITE_WEIGHT: 'WRITE_WEIGHT',
  PROFILE_LINKS_READ: 'PROFILE_LINKS_READ', PROFILE_LINKS_WRITE: 'PROFILE_LINKS_WRITE',
  LABEL_SCAN: 'LABEL_SCAN', TAG_LINKS: 'TAG_LINKS', REMOTE: 'REMOTE', MANAGE_MATERIALS: 'MANAGE_MATERIALS', MANAGE_SPOOLS: 'MANAGE_SPOOLS',
} as const;

// Materials and spools are provider-owned (`extra="allow"`, most fields optional in the OpenAPI schema); the UI reads this normalised
// subset, which every provider fills in (null when it has none). `material`: the BASE type only ("PLA"); the variant is `subtype`
// ("standard", "plus", "silk", "cf"...; null only when `material` is null). `color_hex`: "#RRGGBB". `profile_links`:
// `{orca printer preset: [orca filament presets]}`; null = the provider has none / cannot read them.
export type InvMaterial = Refine<Schemas['InvMaterialOut'], {
  name: string;
  material: string | null;
  subtype: string | null;
  color_hex: string | null;
  vendor: string | null;
  density: number | null;
  diameter: number | null;
  profile_links: Record<string, string[]> | null;
}>;

// `remaining_g`: effective remaining (a queued, not yet synced, deduction already applied). `unsynced`: `remaining_g` is a queued value
// the provider has not received yet (list reads only). `url`: deep link into the provider's own UI, when it has one.
type InvSpoolFields = {
  material_ref: string | null;
  material: InvMaterial | null;
  remaining_g: number | null;
  initial_g: number | null;
  location: string | null;
  label: string;
  url: string | null;
};
export type InvSpool = Refine<Schemas['InvSpoolListItemOut'], InvSpoolFields>;
/** A spool as a write returns it (no `unsynced`). */
export type InvSpoolRow = Refine<Schemas['InvSpoolOut'], InvSpoolFields>;

/** A list read: served from the last-known cache (`stale`, as of `as_of`) while the provider is unreachable. */
export interface InventoryList<T> { provider: string; stale: boolean; as_of: string; items: T[] }

export type SyncStatus = Refine<Schemas['SyncStatusOut'], { max_disconnect_minutes: number | null }>;

export type InventorySettings = Schemas['InventorySettingsOut'];

/** `default_g`: grams below which a spool raises a `spool.low` event; null = no default threshold. `overrides`: per-material thresholds
 *  keyed by material ref; win over the default. */
export type LowStockConfig = Schemas['LowStockOut'];

/** `pre_weight_g`: the weight this target was computed from; `conflict_current_g` (status `conflict`): the weight found in the inventory instead. */
export type PendingWrite = Schemas['PendingWriteOut'];
export type ConflictChoice = 'themis' | 'provider' | 'subtract';

export type SuspendedSpool = Schemas['SuspendedSpoolOut'];

const request = makeRequest(e => {
  let body: unknown = e.text;
  try { body = JSON.parse(e.text); } catch { /* plain text */ }
  const obj = (body && typeof body === 'object' ? body : {}) as { detail?: unknown; error?: unknown };
  const detail = typeof obj.detail === 'string' ? obj.detail : typeof obj.error === 'string' ? obj.error : null;
  return new Error(detail ?? (typeof body === 'string' && body ? `${e.status} ${body}` : `${e.status}`));
});

export const fetchMaterialList = (includeArchived = false): Promise<InventoryList<InvMaterial>> =>
  request(api.GET('/api/v1/inventory/materials', { params: { query: includeArchived ? { include_archived: true } : {} } }));
export const fetchSpoolList = (includeArchived = false): Promise<InventoryList<InvSpool>> =>
  request(api.GET('/api/v1/inventory/spools', { params: { query: includeArchived ? { include_archived: true } : {} } }));
export const fetchMaterials = async (): Promise<InvMaterial[]> => (await fetchMaterialList()).items;
export const fetchSpools = async (): Promise<InvSpool[]> => (await fetchSpoolList()).items;

export const getSyncStatus = (): Promise<SyncStatus> => request(api.GET('/api/v1/inventory/sync-status'));
export const syncNow = (): Promise<Schemas['SyncNowOut']> => request(api.POST('/api/v1/inventory/sync-now'));

export const getInventorySettings = (): Promise<InventorySettings> => request(api.GET('/api/v1/inventory/settings'));
export const saveInventorySettings = (patch: { deduct_on_complete?: boolean; low_stock?: LowStockConfig }): Promise<InventorySettings> =>
  request(api.PUT('/api/v1/inventory/settings', { body: patch }));

/** What a scanned or pasted label / link names: a spool, else a material, else neither (not a code of the active provider). */
export type LabelHit = Schemas['ResolvedLabelOut'];
export const resolveLabel = (text: string): Promise<LabelHit> => request(api.POST('/api/v1/inventory/resolve-label', { body: { text } }));

/** An NFC tag's serial number and the spool it is linked to (`spool_ref` null: none yet). */
export type TagHit = Schemas['InvTagOut'];
export const resolveTag = (uid: string): Promise<TagHit> => request(api.POST('/api/v1/inventory/tags/resolve', { body: { uid } }));
export const linkTag = (spoolRef: string, uid: string): Promise<TagHit> =>
  request(api.POST('/api/v1/inventory/spools/{ref}/tags', { params: { path: { ref: spoolRef } }, body: { uid } }));

// ---- library management (providers that own their library: MANAGE_MATERIALS / MANAGE_SPOOLS / WRITE_WEIGHT) ----

export type MaterialInput = RequestSchemas['MaterialIn'];
export type SpoolInput = RequestSchemas['SpoolIn'];

export const createMaterial = (body: MaterialInput): Promise<InvMaterial> => request(api.POST('/api/v1/inventory/materials', { body }));
export const updateMaterial = (ref: string, patch: Partial<MaterialInput>): Promise<InvMaterial> =>
  request(api.PATCH('/api/v1/inventory/materials/{ref}', { params: { path: { ref } }, body: patch }));
export const archiveMaterial = (ref: string, archived: boolean): Promise<InvMaterial> =>
  request(api.POST('/api/v1/inventory/materials/{ref}/archive', { params: { path: { ref } }, body: { archived } }));
export const createSpool = (body: SpoolInput): Promise<InvSpoolRow> => request(api.POST('/api/v1/inventory/spools', { body }));
export const updateSpool = (ref: string, patch: { label?: string | null; location?: string | null }): Promise<InvSpoolRow> =>
  request(api.PATCH('/api/v1/inventory/spools/{ref}', { params: { path: { ref } }, body: patch }));
export const archiveSpool = (ref: string, archived: boolean): Promise<InvSpoolRow> =>
  request(api.POST('/api/v1/inventory/spools/{ref}/archive', { params: { path: { ref } }, body: { archived } }));
export const setSpoolWeight = (ref: string, remainingG: number): Promise<InvSpoolRow> =>
  request(api.PUT('/api/v1/inventory/spools/{ref}/remaining', { params: { path: { ref } }, body: { remaining_g: remainingG } }));

export const setProfileLinks = (materialRef: string, links: Record<string, string[]>): Promise<InvMaterial> =>
  request(api.PATCH('/api/v1/inventory/materials/{ref}/profile-links', { params: { path: { ref: materialRef } }, body: { links } }));

export const listPendingWrites = (): Promise<Refine<Schemas['PendingWritesOut'], { items: PendingWrite[] }>> => request(api.GET('/api/v1/inventory/pending-writes'));
export const flushPendingWrites = (): Promise<Schemas['FlushedOut']> => request(api.POST('/api/v1/inventory/pending-writes/flush'));
export const discardPendingWrite = (id: number): Promise<PendingWrite> => request(api.POST('/api/v1/inventory/pending-writes/{write_id}/discard', { params: { path: { write_id: id } } }));
export const resolveWeightConflict = (id: number, choice: ConflictChoice): Promise<PendingWrite> =>
  request(api.POST('/api/v1/inventory/pending-writes/{write_id}/resolve-conflict', { params: { path: { write_id: id } }, body: { choice } }));
export const resolvePendingWrite = (id: number, targetG?: number): Promise<PendingWrite> =>
  request(api.POST('/api/v1/inventory/pending-writes/{write_id}/resolve', { params: { path: { write_id: id } }, body: targetG === undefined ? {} : { target_g: targetG } }));
export const listSuspended = (): Promise<Schemas['TrackingOut']> => request(api.GET('/api/v1/inventory/tracking'));
export const resumeTracking = (spoolRef: string, remainingG?: number): Promise<Schemas['ResumeTrackingOut']> =>
  request(api.POST('/api/v1/inventory/spools/{ref}/resume-tracking', { params: { path: { ref: spoolRef } }, body: remainingG === undefined ? {} : { remaining_g: remainingG } }));

// ---- naming / presentation (neutral: nothing here knows which provider is active) ----

export function materialDisplayName(m: Pick<InvMaterial, 'name' | 'vendor'>): string {
  return m.vendor ? `${m.vendor} ${m.name}` : m.name;
}

export function spoolDisplayName(s: InvSpool): string {
  return s.material ? materialDisplayName(s.material) : s.label || `Spool ${s.ref}`;
}

export function spoolRowLabel(spool: InvSpool): string {
  return `#${spool.ref} ${spoolDisplayName(spool)}${spool.material?.material ? ` ${spool.material.material}` : ''}`;
}

/** "412g left" (+ "not yet synced" while a queued deduction hasn't reached the provider). */
export function remainingLabel(spool: InvSpool): string | null {
  if (spool.remaining_g == null) return null;
  return `${Math.round(spool.remaining_g)}g left${spool.unsynced ? ' · not yet synced' : ''}`;
}

/** "Shelf B · 412g" — where the spool lives and what's left, so the right one can be found and trusted. */
export function spoolDetail(spool: InvSpool): string {
  return [spool.location?.trim() || null, remainingLabel(spool)].filter(Boolean).join(' · ');
}

/** Whether a spool matches what was typed in a spool search box (empty = all). */
export function spoolMatches(s: InvSpool, query: string): boolean {
  const q = query.trim().toLowerCase();
  return [s.ref, spoolDisplayName(s), s.material?.material ?? '', s.location ?? ''].some(text => text.toLowerCase().includes(q));
}

export function spoolColor(s: InvSpool): string {
  return s.material?.color_hex || UNKNOWN_DOT_COLOR;
}

/** `{preset: [profiles]}` of a material (empty when it has none). */
export function profileLinks(m: Pick<InvMaterial, 'profile_links'> | null | undefined): Record<string, string[]> {
  return m?.profile_links ?? {};
}

/** The slot fields to set when `spool` is loaded into a printer slot (profile resolved for the printer's preset). */
export function slotPatchForSpool(
  spool: InvSpool, provider: string, printerPreset: string | null, current?: Pick<LoadedFilament, 'color' | 'filament_profile'>,
): Partial<LoadedFilament> {
  const profiles = printerPreset ? profileLinks(spool.material)[printerPreset] ?? null : null;
  return {
    inventory: { provider, spool_ref: spool.ref },
    // The slot keeps its own copy of the material's tuple (matching reads only this, never the bound spool's current material).
    manufacturer: spool.material?.vendor ?? null,
    type: spool.material?.material ?? '',
    subtype: spool.material?.material ? spool.material.subtype ?? 'standard' : null,
    color: spool.material?.color_hex || current?.color || '',
    filament_profile: profiles?.length === 1 ? profiles[0] : (current?.filament_profile ?? null),
    name: spoolDisplayName(spool),
  };
}

/** What a slot is bound to, only when that is the active provider's spool (a binding to another provider means nothing here). */
export function activeSlotRef(slot: Parameters<typeof slotBinding>[0], provider: string | null): string | null {
  const b = slotBinding(slot);
  return b && (provider === null || b.provider === provider) ? b.ref : null;
}

export type SyncTone = 'success' | 'stale' | 'fail' | 'disconnected';

/** disconnected (red): the provider has been unreachable (an outage is open). fail (red): the last attempt errored.
 *  stale (orange): no error but the last good sync is over two intervals old (or never). success (green) otherwise. */
export function syncTone(s: SyncStatus): SyncTone {
  if (s.disconnected_since) return 'disconnected';
  if (s.last_error) return 'fail';
  if (!s.last_sync_at) return 'stale';
  return Date.now() - new Date(s.last_sync_at).getTime() > 2 * s.interval_minutes * 60_000 ? 'stale' : 'success';
}

// ---- hooks ----

export interface InventoryProvider {
  /** The plugin in use (selected and enabled), or null: nothing inventory-related should be offered. */
  plugin: PluginSummary | null;
  id: string | null;
  has: (capability: string) => boolean;
}

export function useInventory(): InventoryProvider {
  const plugin = useCapabilityProvider(INVENTORY_CAPABILITY);
  const has = useCallback((c: string) => !!plugin && featuresOf(plugin, INVENTORY_CAPABILITY).includes(c), [plugin]);
  return useMemo(() => ({ plugin, id: plugin?.id ?? null, has }), [plugin, has]);
}

function useList<T>(enabled: boolean, load: () => Promise<InventoryList<T>>, key: string | null) {
  const [reading, setReading] = useState<{ items: T[]; stale: boolean; as_of: string | null }>({ items: [], stale: false, as_of: null });
  useEffect(() => {
    if (!enabled) { setReading({ items: [], stale: false, as_of: null }); return; }
    let alive = true;
    load()
      .then(r => { if (alive) setReading({ items: Array.isArray(r.items) ? r.items : [], stale: !!r.stale, as_of: r.as_of ?? null }); })
      .catch(() => { if (alive) setReading({ items: [], stale: false, as_of: null }); });
    return () => { alive = false; };
    // `key` (the active provider) re-runs the load when the provider is switched
  }, [enabled, key]); // eslint-disable-line react-hooks/exhaustive-deps
  return reading;
}

export function useMaterialReading(enabled: boolean) {
  const { id } = useInventory();
  return useList<InvMaterial>(enabled, fetchMaterialList, id);
}
export function useSpoolReading(enabled: boolean) {
  const { id } = useInventory();
  return useList<InvSpool>(enabled, fetchSpoolList, id);
}
export const useMaterials = (enabled: boolean): InvMaterial[] => useMaterialReading(enabled).items;
export const useSpools = (enabled: boolean): InvSpool[] => useSpoolReading(enabled).items;

const SYNC_STATUS_POLL_MS = 30000;

export function useSyncStatus(enabled = true): { status: SyncStatus | null; refetch: () => void } {
  const [status, setStatus] = useState<SyncStatus | null>(null);
  const [tick, setTick] = useState(0);
  const refetch = useCallback(() => setTick(t => t + 1), []);
  useEffect(() => {
    if (!enabled) { setStatus(null); return; }
    let alive = true;
    const poll = () => { getSyncStatus().then(s => { if (alive) setStatus(s); }).catch(() => { /* keep the last-known status */ }); };
    poll();
    const id = setInterval(poll, SYNC_STATUS_POLL_MS);
    return () => { alive = false; clearInterval(id); };
  }, [tick, enabled]);
  return { status, refetch };
}
