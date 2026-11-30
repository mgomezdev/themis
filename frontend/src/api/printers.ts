import { apiFetch } from './client';
import type { Refine, Schemas } from './schemaTypes';

const BASE = '/api/v1/printers';

async function request<T>(url: string, init?: RequestInit): Promise<T> {
  const resp = await apiFetch(url, init);
  if (!resp.ok) {
    const text = await resp.text().catch(() => resp.statusText);
    throw new Error(`${resp.status} ${text}`);
  }
  if (resp.status === 204) return undefined as T;
  return resp.json();
}

export interface ConnectionField {
  name: string;
  label: string;
  field_type: 'text' | 'password' | 'number';
  required: boolean;
  default: string | number | null;
  placeholder: string;
  help_text: string;
  quick_add: boolean;   // an input on the scan's quick-add row (BIZ-369)
  connects?: boolean;   // false = a per-print option: editing it never voids a confirmed setup
}

/** One printer model a plugin declares. The add-printer flow picks manufacturer -> model; the plugin serves the printer. */
export type PrinterType = Refine<Schemas['PrinterTypeOut'], {
  bed_mm: [number, number];
  connection_fields: ConnectionField[];
}>;

/** A registry entry (`GET /printer-models`): a stable UUID plus whether the model is usable right now. */
export type PrinterModelEntry = Refine<Schemas['PrinterModelListItem'], {
  bed_mm: [number, number];
  dormant_reason: 'plugin_removed' | 'plugin_disabled' | 'model_removed' | null;
  slicer_profile_count?: number;      // slicer machine profiles mapped for this model (BIZ-294); absent on a PATCH response
}>;

export interface LoadedFilament {
  slot: number;
  filament_id: string | null;          // Bambu AMS code (e.g. "GFL99") or null — NOT a Spoolman id
  name: string;
  type: string;
  color: string;
  subtype?: string | null;             // "standard" (plain), "plus", "silk", "cf"... — the server always supplies one for a typed slot
  manufacturer?: string | null;        // the maker, null = unknown
  reported?: boolean;                  // the printer's hardware reports this slot (telemetry replaces its tuple on every report)
  empty?: boolean;                     // a tool-changer placeholder for an empty tool
  filament_profile?: string | null;    // OrcaSlicer filament preset used to slice with this filament
  /** The inventory spool loaded here: `{provider, spool_ref}` (null = unbound). Write this one. */
  inventory?: { provider: string; spool_ref: string } | null;
  spoolman_spool_id?: string | null;   // legacy mirror of `inventory.spool_ref` (read-only here; the server keeps it in sync)
}

/** The provider every pre-namespacing row (a bare numeric `filament_id`, a `spoolman_spool_id`) belongs to. */
export const LEGACY_PROVIDER = 'spoolman';

/** What a slot is bound to: the `inventory` pair, else the legacy mirror (an older server / row that predates it). */
export function slotBinding(slot: Pick<LoadedFilament, 'inventory' | 'spoolman_spool_id'>): { provider: string; ref: string } | null {
  if (slot.inventory === null) return null;                     // explicitly unbound (the legacy mirror may still be echoed)
  if (slot.inventory?.spool_ref) return { provider: slot.inventory.provider, ref: slot.inventory.spool_ref };
  if (slot.spoolman_spool_id) return { provider: LEGACY_PROVIDER, ref: String(slot.spoolman_spool_id) };
  return null;
}

/** A physical nozzle: diameter and flow. A model maps one slicer machine profile per variant (BIZ-294). */
export interface NozzleVariant {
  diameter_mm: number;
  flow: 'standard' | 'high_flow';
}

export const variantLabel = (v: NozzleVariant): string => `${v.diameter_mm}mm${v.flow === 'high_flow' ? ' high-flow' : ''}`;
export const sameVariant = (a: NozzleVariant | null | undefined, b: NozzleVariant | null | undefined): boolean =>
  !!a && !!b && a.diameter_mm === b.diameter_mm && a.flow === b.flow;

export interface PrinterTopology {
  tools: { id: string; nozzle_mm: number }[];
  positions: { id: string; filament: Record<string, unknown> | null }[];
  swapping: boolean;
}

export function refreshPrinterTopology(id: number, configuration?: Record<string, unknown>): Promise<{ topology: PrinterTopology; revision: number }> {
  return request(`${BASE}/${id}/topology/refresh`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(configuration ? { configuration } : {}) });
}

// `loaded_filaments`, `topology`, `nozzle_variant`, `orca_printer_profiles` and `slice_overrides` are free-form JSON in the OpenAPI schema,
// so they are narrowed here; `print_artifact_kind` stays the generated union (it also admits `project_3mf`).
export type ApiPrinter = Refine<Schemas['PrinterOut'], {
  topology: PrinterTopology | null;
  loaded_filaments: LoadedFilament[];
  orca_printer_profiles: string[];
  nozzle_variant: NozzleVariant | null;
  /** Slicer setting overrides for every job this printer slices; the job's and the 3MF's own changes win over them. */
  slice_overrides: Record<string, string>;
}>;

export interface CreatePrinterBody {
  name?: string;                        // default: "<model> <last IP octet>"
  plugin_id: string;
  manufacturer_id: string;
  model_id: string;
  connection_config: Record<string, unknown>;
  bed_x_mm?: number;                    // default: the declared model's bed (a custom model's is the user's input)
  bed_y_mm?: number;
  orca_printer_profiles?: string[];
  machine_profile_override?: string | null;
  nozzle_variant?: NozzleVariant | null;
  loaded_filaments?: LoadedFilament[];
}

export interface UpdatePrinterBody {
  name?: string;
  manufacturer_id?: string;
  model_id?: string;
  connection_config?: Record<string, unknown>;
  orca_printer_profiles?: string[];
  machine_profile_override?: string | null;
  nozzle_variant?: NozzleVariant | null;   // null = the model's default variant; omit to leave unchanged
  enabled?: boolean;
  queue_on?: boolean;
  loaded_filaments?: LoadedFilament[];
  build_plate_type?: string | null;
  no_snapshots_while_idle?: boolean;
  bed_x_mm?: number;
  bed_y_mm?: number;
  bed_z_mm?: number | null;                     // null clears (use the machine profile's height)
  machine_rate_per_hour?: number | null;
  preferred_slicer_plugin_id?: string | null;   // null clears (use the default); omit to leave unchanged
  slice_overrides?: Record<string, string> | null;   // whole-dict replace; null/{} clears; omit to leave unchanged
  default_process_profile?: string | null;     // null clears; must be compatible with the printer's machine profile
  single_colour_only?: boolean;
  waiver_flag_at?: number;
  waiver_stop_at?: number;
  quiet_start?: string | null;
  quiet_end?: string | null;
}

export type MachinePreset = Refine<Schemas['OrcaMachineOut'], { source: 'system' | 'user' }>;

export function fetchMachineCatalog(providerId?: string): Promise<MachinePreset[]> {
  const query = providerId ? `?provider_plugin_id=${encodeURIComponent(providerId)}` : '';
  return request(`${BASE}/orca-machine-catalog${query}`);
}

export function rescanProfiles(): Promise<Schemas['app__api__schemas__printers__RescanOut']> {
  return request(`${BASE}/rescan-profiles`, { method: 'POST' });
}

export function fetchPrinterTypes(): Promise<PrinterType[]> {
  return request(`${BASE}/types`);
}

export function fetchPrinterModels(): Promise<PrinterModelEntry[]> {
  return request('/api/v1/printer-models');
}

export function setPrinterModelEnabled(id: string, enabled: boolean): Promise<PrinterModelEntry> {
  return updatePrinterModel(id, { enabled });
}

export function updatePrinterModel(id: string, body: { enabled?: boolean; default_slicer_plugin_id?: string | null }): Promise<PrinterModelEntry> {
  return request(`/api/v1/printer-models/${encodeURIComponent(id)}`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
}

export type PrinterSlicerDraft = Pick<UpdatePrinterBody, 'preferred_slicer_plugin_id' | 'nozzle_variant' | 'machine_profile_override'>;

export function printerSlicerPatch(draft: PrinterSlicerDraft, printer: ApiPrinter): PrinterSlicerDraft {
  const override = draft.machine_profile_override?.trim() || null;
  return {
    nozzle_variant: draft.nozzle_variant ?? null,
    ...(draft.preferred_slicer_plugin_id !== (printer.preferred_slicer_plugin_id ?? null)
      ? { preferred_slicer_plugin_id: draft.preferred_slicer_plugin_id } : {}),
    ...(override !== (printer.machine_profile_override || null) ? { machine_profile_override: override } : {}),
  };
}

export function fetchPrinters(): Promise<ApiPrinter[]> {
  return request(BASE);
}

/** Indexes of the slots whose bound spool differs from what the printer reports (skipped by the queue's filament matching). */
export type SlotConflicts = Schemas['SlotConflictsOut'];
export function fetchSlotConflicts(id: number): Promise<SlotConflicts> {
  return request(`${BASE}/${id}/slot-conflicts`);
}

export function fetchPrinter(id: number): Promise<ApiPrinter> {
  return request(`${BASE}/${id}`);
}

export function createPrinter(body: CreatePrinterBody): Promise<ApiPrinter> {
  return request(BASE, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
}

export function updatePrinter(id: number, body: UpdatePrinterBody): Promise<ApiPrinter> {
  return request(`${BASE}/${id}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
}

export function deletePrinter(id: number): Promise<void> {
  return request(`${BASE}/${id}`, { method: 'DELETE' });
}

export function testConnection(body: {
  printer_type: string;
  connection_config: Record<string, unknown>;
}): Promise<Schemas['TestConnectionOut']> {
  return request(`${BASE}/test-connection`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
}

export type SavedPrinterTest = Schemas['SavedPrinterTestOut'];

/** Test a saved printer with its stored config; success makes it configured (BIZ-369). */
export function testSavedPrinter(id: number): Promise<SavedPrinterTest> {
  return request(`${BASE}/${id}/test`, { method: 'POST' });
}

export function pausePrinter(id: string): Promise<void> {
  return request(`${BASE}/${id}/pause`, { method: 'POST' });
}

export function resumePrinter(id: string): Promise<void> {
  return request(`${BASE}/${id}/resume`, { method: 'POST' });
}

export function stopPrinter(id: string): Promise<void> {
  return request(`${BASE}/${id}/stop`, { method: 'POST' });
}

export function setLight(id: string, on: boolean): Promise<void> {
  return request(`${BASE}/${id}/light`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ on }),
  });
}

export function jogZ(id: string, distanceMm: number): Promise<void> {
  return request(`${BASE}/${id}/jog-z`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ distance_mm: distanceMm }),
  });
}

export function setFanSpeed(
  id: string,
  fan: 'model' | 'auxiliary' | 'box',
  speedPct: number,
): Promise<void> {
  return request(`${BASE}/${id}/fan`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ fan, speed_pct: speedPct }),
  });
}

export function setBedTemp(id: string, celsius: number): Promise<void> {
  return request(`${BASE}/${id}/bed-temp`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ celsius }),
  });
}

export type Axis = 'X' | 'Y' | 'Z';

export function jogAxis(id: string | number, axis: Axis, distanceMm: number): Promise<void> {
  return request(`${BASE}/${id}/jog`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ axis, distance_mm: distanceMm }),
  });
}

export function homePrinter(id: string | number, axes: 'all' | Axis = 'all'): Promise<void> {
  return request(`${BASE}/${id}/home`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ axes }),
  });
}

export function setNozzleTemp(id: string | number, celsius: number): Promise<void> {
  return request(`${BASE}/${id}/nozzle-temp`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ celsius }),
  });
}

export function setChamberTemp(id: string | number, celsius: number): Promise<void> {
  return request(`${BASE}/${id}/chamber-temp`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ celsius }),
  });
}

/** Send a gcode/3mf/bgcode file straight to the printer, bypassing the queue; `start` also begins printing it. */
export function uploadToPrinter(
  id: string | number, file: File, start: boolean,
): Promise<Schemas['PrinterUploadOut']> {
  const form = new FormData();
  form.append('file', file);
  form.append('start', start ? 'true' : 'false');
  return request(`${BASE}/${id}/upload`, { method: 'POST', body: form });
}

export function reconnectPrinter(id: string): Promise<void> {
  return request(`${BASE}/${id}/reconnect`, { method: 'POST' });
}

/** Mark the printer ready for new work (plate cleared) so it can claim the next job.
 *  Same endpoint a QR code / home-automation trigger would hit. */
export function markPlateCleared(id: string | number, results?: PlateResultsIn): Promise<PlateClearedOut> {
  return request(`${BASE}/${id}/plate-cleared`, results
    ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(results) }
    : { method: 'POST' });
}

/** What printed on the plate being cleared (BIZ-364): parts not listed all succeeded. */
export interface PlateResultsIn {
  job_id: number;
  results: { project_item_id: number; quantity_failed: number }[];
  clear_waiver?: boolean;          // BIZ-365: a test print that came out fine clears its printer's waiver
}

export type PlateClearedOut = Refine<Schemas['PlateClearedOut'], {
  /** Finished plates cleared without results: the default applied to each (see Settings → Print defaults). */
  assumed?: (Refine<Schemas['AssumedPlate'], { result: 'assumed_good' | 'assumed_failed' }>)[] | null;
}>;

/** The project job whose results are still to report on this printer's plate; `job_id` null = nothing to ask. */
export type PlateResults = Schemas['PlateResultsOut'];

/** A part this printer keeps failing and no longer gets (BIZ-365). */
export type PartWaiver = Schemas['WaiverOut'];

export const listWaivers = (id: number) => request<PartWaiver[]>(`${BASE}/${id}/waivers`);
export async function clearWaiver(id: number, waiverId: number): Promise<void> {
  const resp = await apiFetch(`${BASE}/${id}/waivers/${waiverId}`, { method: 'DELETE' });
  if (!resp.ok) throw new Error(`${resp.status} ${await resp.text().catch(() => resp.statusText)}`);
}
export async function clearAllWaivers(id: number): Promise<void> {
  const resp = await apiFetch(`${BASE}/${id}/waivers`, { method: 'DELETE' });
  if (!resp.ok) throw new Error(`${resp.status} ${await resp.text().catch(() => resp.statusText)}`);
}
export const testPrintWaiver = (id: number, waiverId: number) =>
  request<Schemas['TestPrintOut']>(`${BASE}/${id}/waivers/${waiverId}/test-print`, { method: 'POST' });

export function getPlateResults(id: string | number): Promise<PlateResults> {
  return request(`${BASE}/${id}/plate-results`);
}

export type DiscoveredPrinter = Refine<Schemas['DiscoveredPrinterOut'], { connection_config: Record<string, string | number> }>;

export type DiscoveryResult = Refine<Schemas['DiscoverOut'], { found: DiscoveredPrinter[] }>;

/** Sweep the given IP ranges (empty = the server's own /24) for printers answering a vendor's discovery signature. */
export function discoverPrinters(ranges: string[], pluginId?: string): Promise<DiscoveryResult> {
  return request(`${BASE}/discover`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ ranges, ...(pluginId ? { plugin_id: pluginId } : {}) }),
  });
}
