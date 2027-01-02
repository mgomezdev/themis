import { api, makeRequest, statusAndText, uploadForm } from './client';
import type { Refine, RequestSchemas, Schemas } from './schemaTypes';
import type { JobId, PrinterId, ProjectItemId } from './ids';
import { asPrinterId } from './ids';

const BASE = '/api/v1/printers';

const request = makeRequest(statusAndText);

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
  slicer_profile_count?: number;      // slicer machine profiles mapped for this model (BIZ-294); absent on a PATCH response
}>;

export type LoadedFilament = {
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
};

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
export type NozzleVariant = {
  diameter_mm: number;
  flow: 'standard' | 'high_flow';
};

export const variantLabel = (v: NozzleVariant): string => `${v.diameter_mm}mm${v.flow === 'high_flow' ? ' high-flow' : ''}`;
export const sameVariant = (a: NozzleVariant | null | undefined, b: NozzleVariant | null | undefined): boolean =>
  !!a && !!b && a.diameter_mm === b.diameter_mm && a.flow === b.flow;

export interface PrinterTopology {
  tools: { id: string; nozzle_mm: number }[];
  positions: { id: string; filament: Record<string, unknown> | null }[];
  swapping: boolean;
}

export function refreshPrinterTopology(id: PrinterId, configuration?: Record<string, unknown>): Promise<{ topology: PrinterTopology; revision: number }> {
  return request(api.POST('/api/v1/printers/{printer_id}/topology/refresh', { params: { path: { printer_id: id } }, body: configuration ? { configuration } : {} }));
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

/** The request-side shape of a printer body: free-form JSON fields narrowed to what the client sends. */
type PrinterBodyFields = {
  connection_config?: Record<string, unknown>;
  orca_printer_profiles?: string[];
  nozzle_variant?: NozzleVariant | null;      // null = the model's default variant; omit to leave unchanged on update
  loaded_filaments?: LoadedFilament[];
  slice_overrides?: Record<string, string> | null;   // whole-dict replace; null/{} clears; omit to leave unchanged
};

export type CreatePrinterBody = Refine<RequestSchemas['PrinterCreate'], PrinterBodyFields & { connection_config: Record<string, unknown> }>;

export type UpdatePrinterBody = Refine<RequestSchemas['PrinterUpdate'], PrinterBodyFields>;

export type MachinePreset = Schemas['OrcaMachineOut'];

export function fetchMachineCatalog(providerId?: string): Promise<MachinePreset[]> {
  return request(api.GET('/api/v1/printers/orca-machine-catalog', { params: { query: providerId ? { provider_plugin_id: providerId } : {} } }));
}

export function fetchPrinterTypes(): Promise<PrinterType[]> {
  return request(api.GET('/api/v1/printers/types'));
}

export function fetchPrinterModels(): Promise<PrinterModelEntry[]> {
  return request(api.GET('/api/v1/printer-models'));
}

export function setPrinterModelEnabled(id: string, enabled: boolean): Promise<PrinterModelEntry> {
  return updatePrinterModel(id, { enabled });
}

export function updatePrinterModel(id: string, body: { enabled?: boolean; default_slicer_plugin_id?: string | null }): Promise<PrinterModelEntry> {
  return request(api.PATCH('/api/v1/printer-models/{model_uuid}', { params: { path: { model_uuid: id } }, body }));
}

export type PrinterSlicerDraft = Pick<UpdatePrinterBody, 'preferred_slicer_plugin_id' | 'nozzle_variant' | 'machine_profile_override' | 'fit_nozzle'> & {
  /** The chosen nozzle has no mapping on the model yet: add this one before saving the printer (`mapNewNozzle`). */
  newMapping?: { provider_plugin_id: string; nozzle_diameter_mm: number; flow: 'standard' | 'high_flow'; machine_profile: string } | null;
};

export function printerSlicerPatch(draft: PrinterSlicerDraft, printer: ApiPrinter): Omit<PrinterSlicerDraft, 'newMapping'> {
  const override = draft.machine_profile_override?.trim() || null;
  return {
    nozzle_variant: draft.nozzle_variant ?? null,
    ...(draft.fit_nozzle ? { fit_nozzle: true } : {}),
    ...(draft.preferred_slicer_plugin_id !== (printer.preferred_slicer_plugin_id ?? null)
      ? { preferred_slicer_plugin_id: draft.preferred_slicer_plugin_id } : {}),
    ...(override !== (printer.machine_profile_override || null) ? { machine_profile_override: override } : {}),
  };
}

export function fetchPrinters(): Promise<ApiPrinter[]> {
  return request(api.GET('/api/v1/printers'));
}

/** Indexes of the slots whose bound spool differs from what the printer reports (skipped by the queue's filament matching). */
export type SlotConflicts = Schemas['SlotConflictsOut'];
export function fetchSlotConflicts(id: PrinterId): Promise<SlotConflicts> {
  return request(api.GET('/api/v1/printers/{printer_id}/slot-conflicts', { params: { path: { printer_id: id } } }));
}

export function fetchPrinter(id: PrinterId): Promise<ApiPrinter> {
  return request(api.GET('/api/v1/printers/{printer_id}', { params: { path: { printer_id: id } } }));
}

export function createPrinter(body: CreatePrinterBody): Promise<ApiPrinter> {
  return request(api.POST('/api/v1/printers', { body }));
}

/** A saved printer, and what came of setting newly bound spools on the printer itself (only for printers whose slots can be set). */
export type UpdatedPrinter = ApiPrinter & { slot_writes?: Schemas['SlotWriteOut'][] };

export type SlotWrite = Schemas['SlotWriteOut'];

/** The slots that were saved in Themis but not set on the printer. */
export const failedWrites = (saved: UpdatedPrinter): SlotWrite[] => (saved.slot_writes ?? []).filter(w => w.error);

/** Those slots and why, as one text; null when there is nothing to say. */
export function slotWriteProblem(failed: readonly SlotWrite[]): string | null {
  return failed.length ? failed.map(w => `Saved, but slot ${w.slot + 1} was not set on the printer. ${w.error}`).join(' ') : null;
}

/** Set a slot on the printer to its bound spool. Gives the slot as the printer reports it afterwards; throws the printer's reason. */
export async function setSlotOnPrinter(id: PrinterId, index: number): Promise<LoadedFilament> {
  const { error }: Schemas['SlotWriteOut'] = await request(
    api.POST('/api/v1/printers/{printer_id}/slots/{index}/set-on-printer', { params: { path: { printer_id: id, index } } }));
  if (error) throw new Error(error);
  const slot = (await fetchPrinter(id)).loaded_filaments[index];
  if (!slot) throw new Error('The slot is no longer there.');
  return slot;
}

export function updatePrinter(id: PrinterId, body: UpdatePrinterBody): Promise<UpdatedPrinter> {
  return request(api.PATCH('/api/v1/printers/{printer_id}', { params: { path: { printer_id: id } }, body }));
}

export function deletePrinter(id: PrinterId): Promise<void> {
  return request(api.DELETE('/api/v1/printers/{printer_id}', { params: { path: { printer_id: id } } }));
}

export function testConnection(body: {
  printer_type: string;
  connection_config: Record<string, unknown>;
  /** A saved printer being edited: its saved credentials fill in the ones `connection_config` leaves out. */
  printer_id?: PrinterId;
}): Promise<Schemas['TestConnectionOut']> {
  return request(api.POST('/api/v1/printers/test-connection', { body }));
}

export type SavedPrinterTest = Schemas['SavedPrinterTestOut'];

/** Test a saved printer with its stored config; success makes it configured (BIZ-369). */
export function testSavedPrinter(id: PrinterId): Promise<SavedPrinterTest> {
  return request(api.POST('/api/v1/printers/{printer_id}/test', { params: { path: { printer_id: id } } }));
}

export function pausePrinter(id: string): Promise<void> {
  return request(api.POST('/api/v1/printers/{printer_id}/pause', { params: { path: { printer_id: asPrinterId(Number(id)) } } }));
}

export function resumePrinter(id: string): Promise<void> {
  return request(api.POST('/api/v1/printers/{printer_id}/resume', { params: { path: { printer_id: asPrinterId(Number(id)) } } }));
}

export function stopPrinter(id: string): Promise<void> {
  return request(api.POST('/api/v1/printers/{printer_id}/stop', { params: { path: { printer_id: asPrinterId(Number(id)) } } }));
}

export function setLight(id: string, on: boolean): Promise<void> {
  return request(api.POST('/api/v1/printers/{printer_id}/light', { params: { path: { printer_id: asPrinterId(Number(id)) } }, body: { on } }));
}

export function jogZ(id: string, distanceMm: number): Promise<void> {
  return request(api.POST('/api/v1/printers/{printer_id}/jog-z', { params: { path: { printer_id: asPrinterId(Number(id)) } }, body: { distance_mm: distanceMm } }));
}

export function setFanSpeed(
  id: string,
  fan: 'model' | 'auxiliary' | 'box',
  speedPct: number,
): Promise<void> {
  return request(api.POST('/api/v1/printers/{printer_id}/fan', { params: { path: { printer_id: asPrinterId(Number(id)) } }, body: { fan, speed_pct: speedPct } }));
}

export function setBedTemp(id: string, celsius: number): Promise<void> {
  return request(api.POST('/api/v1/printers/{printer_id}/bed-temp', { params: { path: { printer_id: asPrinterId(Number(id)) } }, body: { celsius } }));
}

export type Axis = 'X' | 'Y' | 'Z';

export function jogAxis(id: string | number, axis: Axis, distanceMm: number): Promise<void> {
  return request(api.POST('/api/v1/printers/{printer_id}/jog', { params: { path: { printer_id: asPrinterId(Number(id)) } }, body: { axis, distance_mm: distanceMm } }));
}

export function homePrinter(id: string | number, axes: 'all' | Axis = 'all'): Promise<void> {
  return request(api.POST('/api/v1/printers/{printer_id}/home', { params: { path: { printer_id: asPrinterId(Number(id)) } }, body: { axes } }));
}

/** Nozzle setpoint; `tool` (0-based) targets one tool of a multi-tool printer. */
export function setNozzleTemp(id: string | number, celsius: number, tool?: number): Promise<void> {
  const body = tool === undefined ? { celsius } : { celsius, tool };
  return request(api.POST('/api/v1/printers/{printer_id}/nozzle-temp', { params: { path: { printer_id: asPrinterId(Number(id)) } }, body }));
}

/** Make tool `tool` (0-based) the active one (capability `tool_select`). */
export function selectTool(id: string | number, tool: number): Promise<void> {
  return request(api.POST('/api/v1/printers/{printer_id}/tool', { params: { path: { printer_id: asPrinterId(Number(id)) } }, body: { tool } }));
}

export function setChamberTemp(id: string | number, celsius: number): Promise<void> {
  return request(api.POST('/api/v1/printers/{printer_id}/chamber-temp', { params: { path: { printer_id: asPrinterId(Number(id)) } }, body: { celsius } }));
}

/** Send a gcode/3mf/bgcode file straight to the printer, bypassing the queue; `start` also begins printing it. */
export function uploadToPrinter(
  id: string | number, file: File, start: boolean,
): Promise<Schemas['PrinterUploadOut']> {
  const form = new FormData();
  form.append('file', file);
  form.append('start', start ? 'true' : 'false');
  return uploadForm(`${BASE}/${id}/upload`, form, statusAndText);
}

export function reconnectPrinter(id: string): Promise<void> {
  return request(api.POST('/api/v1/printers/{printer_id}/reconnect', { params: { path: { printer_id: asPrinterId(Number(id)) } } }));
}

/** BIZ-414: end the hold Themis placed itself (a print it didn't send, an alarm, a halted print, a lost connection). */
export function resumeHold(id: string): Promise<void> {
  return request(api.POST('/api/v1/printers/{printer_id}/resume-hold', { params: { path: { printer_id: asPrinterId(Number(id)) } } }));
}

/** Mark the printer ready for new work (plate cleared) so it can claim the next job.
 *  Same endpoint a QR code / home-automation trigger would hit. */
export function markPlateCleared(id: string | number, results?: PlateResultsIn | { report_later: true }): Promise<PlateClearedOut> {
  return request(api.POST('/api/v1/printers/{printer_id}/plate-cleared', { params: { path: { printer_id: asPrinterId(Number(id)) } }, ...(results ? { body: results } : {}) }));
}

/** One object on the plate that didn't succeed (BIZ-404): red = failed, yellow = did not print. */
export interface ObjectMark { label: string; state: 'failed' | 'not_printed'; project_item_id?: ProjectItemId | null }

/** A plate-map closeout: the objects that didn't succeed, or the whole plate failed. Everything else succeeded. */
export interface Closeout { objects: ObjectMark[]; whole_plate_failed: boolean }

/** What printed on the plate being cleared: a plate-map closeout (BIZ-404), or per-part failed counts (BIZ-364, API callers). */
export interface PlateResultsIn extends Partial<Closeout> {
  job_id: JobId;
  results?: { project_item_id: ProjectItemId; quantity_failed: number }[];
  report_later?: boolean;          // other unreported plates of this printer stay awaiting results
  clear_waiver?: boolean;          // BIZ-365: a test print that came out fine clears its printer's waiver
}

export type PlateClearedOut = Refine<Schemas['PlateClearedOut'], {
  /** Finished plates cleared without results: the default applied to each (see Settings → Print defaults). */
  assumed?: Schemas['AssumedPlate'][] | null;
}>;

/** The project job whose results are still to report on this printer's plate; `job_id` null = nothing to ask. */
/** The finished job whose plate is to be closed out: its parts and its plate map (BIZ-404). A footprint is a polygon of
 *  [x, y] points in bed mm (the plate map's `Footprint`). */
export type PlateResults = Refine<Schemas['PlateResultsOut'], {
  objects: (Omit<Schemas['PlateObjectOut'], 'footprint'> & { footprint: { polygon: [number, number][] } | null })[];
}>;

/** A part this printer keeps failing and no longer gets (BIZ-365). */
export type PartWaiver = Schemas['WaiverOut'];

export const listWaivers = (id: PrinterId) => request<PartWaiver[]>(api.GET('/api/v1/printers/{printer_id}/waivers', { params: { path: { printer_id: id } } }));
export async function clearWaiver(id: PrinterId, waiverId: number): Promise<void> {
  await request(api.DELETE('/api/v1/printers/{printer_id}/waivers/{waiver_id}', { params: { path: { printer_id: id, waiver_id: waiverId } } }));
}
export async function clearAllWaivers(id: PrinterId): Promise<void> {
  await request(api.DELETE('/api/v1/printers/{printer_id}/waivers', { params: { path: { printer_id: id } } }));
}
export const testPrintWaiver = (id: PrinterId, waiverId: number) =>
  request<Schemas['TestPrintOut']>(api.POST('/api/v1/printers/{printer_id}/waivers/{waiver_id}/test-print', { params: { path: { printer_id: id, waiver_id: waiverId } } }));

export function getPlateResults(id: string | number): Promise<PlateResults> {
  return request(api.GET('/api/v1/printers/{printer_id}/plate-results', { params: { path: { printer_id: asPrinterId(Number(id)) } } }));
}

export type DiscoveredPrinter = Refine<Schemas['DiscoveredPrinterOut'], { connection_config: Record<string, string | number> }>;

export type DiscoveryResult = Refine<Schemas['DiscoverOut'], { found: DiscoveredPrinter[] }>;

/** Sweep the given IP ranges (empty = the server's own /24) for printers answering a vendor's discovery signature. */
export function discoverPrinters(ranges: string[], pluginId?: string): Promise<DiscoveryResult> {
  return request(api.POST('/api/v1/printers/discover', { body: { ranges, ...(pluginId ? { plugin_id: pluginId } : {}) } }));
}

/** The active print's objects and their live state, for skipping (BIZ-396). `job_id` null = nothing to skip. */
export type PrintObjects = Refine<Schemas['PrintObjectsOut'], {
  objects: (Omit<Schemas['PrintObjectOut'], 'footprint'> & { footprint: { polygon: [number, number][] } | null })[];
}>;

export function getPrintObjects(id: PrinterId): Promise<PrintObjects> {
  return request(api.GET('/api/v1/printers/{printer_id}/print-objects', { params: { path: { printer_id: id } } }));
}

/** Stop printing these objects; the rest of the plate keeps printing. Returns the updated states. */
export function skipObjects(id: PrinterId, labels: string[]): Promise<PrintObjects> {
  return request(api.POST('/api/v1/printers/{printer_id}/skip-objects', { params: { path: { printer_id: id } }, body: { labels } }));
}
