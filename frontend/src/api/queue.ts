import type { FilamentAsk } from '../lib/filamentAsk';
import { useEffect, useMemo, useSyncExternalStore } from 'react';
import { useResource, type LoadStatus } from './resource';
import { api, makeRequest, openLiveSocket, statusAndText, uploadForm, withKeyParam } from './client';
import { parseWsMessage } from './wsMessages';
import type { Refine, RequestSchemas, Schemas } from './schemaTypes';
import type { Closeout, PlateResults } from './printers';
import type { FileId, JobId, OrderId, PrinterId, ProjectId, ProjectItemId } from './ids';

export type ApiPlate = Schemas['PlateOut'];

export type ApiUploadedFile = Pick<Schemas['LibraryFileOut'], 'id' | 'original_filename' | 'folder' | 'plate_count'>;

export type PrinterProfiles = Schemas['PrinterProfilesOut'];

// The 3MF's colour and type are free-form in the OpenAPI schema (`JsonValue`).
export type ModelFilament = Refine<Schemas['ModelFilamentOut'], { color: string; type: string }>;

/** One model colour of a multi-material job: pinned to a tool (`tool_index`) or an ask matched against the printer's slots. */
export type FilamentMapEntry = { model_filament: number; tool_index: number | null } & FilamentAsk;

export interface PrinterConfigInput extends Partial<FilamentAsk> {
  printer_id: PrinterId;
  print_profile: string;
  filament_profile?: string | null;
  tool_index?: number | null;
  filament_map?: FilamentMapEntry[] | null;
}

/** Eligible on any printer of the registry model `model_uuid` (BIZ-294); null = any printer at all (BIZ-357). */
export interface ModelTargetInput extends Partial<FilamentAsk> {
  model_uuid: string | null;
  print_profile: string;
  filament_profile?: string | null;
}

// `filament_map` is a free-form JSON list in the OpenAPI schema. `model_uuid` null = "Any printer"; `model_label` is "<manufacturer> <model>".
export type ApiModelTarget = Refine<Schemas['ModelTargetOut'], { filament_map: FilamentMapEntry[] | null }>;

type FilamentBreakdown = { extruder_index: number; filament_profile: string | null; grams: number };

// Free-form JSON in the OpenAPI schema (`overrides`, the breakdowns, `estimate_preset_label`, `slice_cache_info`) is narrowed here.
type JobJson = {
  overrides: Record<string, string> | null;
  actual_filament_breakdown: FilamentBreakdown[] | null;
  estimate_filament_breakdown: FilamentBreakdown[] | null;
  estimate_preset_label: { printer_name: string; machine_profile: string; process_profile: string; filament_profiles: string[] } | null;
  slice_cache_info: SliceCacheInfo | null;
};

type JobRow = Refine<Schemas['JobListOut'], JobJson & { model_targets: ApiModelTarget[] }>;
// Keys every job-shaped response carries (`GET /jobs`, `GET /queue`, and the job mutations); the rest are optional on `ApiJob`.
type JobCommonKey = 'id' | 'uploaded_file_id' | 'plate_number' | 'order_id' | 'assigned_printer_id' | 'queue_position' | 'status'
  | 'created_at' | 'updated_at' | 'save_slice' | 'save_slice_name' | 'allow_cached_slice' | 'sliced_version_id' | 'slice_cache_info'
  | 'project_id' | 'not_before' | 'estimate_status' | 'estimate_seconds' | 'estimate_filament_grams';
type QueueRow = Refine<Schemas['QueueJobOut'], Pick<JobJson, 'slice_cache_info'> & { model_targets: ApiModelTarget[] }>;

/**
 * One job as the screens read it. The backend returns three shapes: `/queue` rows (`QueueJobOut`: block reason, pool, low-stock
 * warning, project, not-before and slice estimates), `/jobs` rows (`JobListOut`) and the job mutations (`JobOut`, no materials/eligible printers), so
 * only the keys they share are required. */
export type ApiJob = Pick<JobRow, JobCommonKey> & Partial<Omit<JobRow, JobCommonKey>> & Partial<Pick<QueueRow, 'block_reason' | 'pool_group_id' | 'low_stock_warning' | 'waiting_reason'>>;

/** What the job mutations (`POST /jobs`, cancel, schedule, cost, project, ...) return: the full job row, without materials or eligible printers. */
export type ApiJobOut = Refine<Schemas['JobOut'], JobJson>;

/** A pooled print group of a queued project (BIZ-362): one queue entry each idle printer packs its next plate from. */
export type QueuePool = Schemas['QueuePoolOut'];

export const getQueuePools = () => request<QueuePool[]>(api.GET('/api/v1/queue/pools'));

/** The latest slicing-cache decision for a job (+ the outcome of saving its slice), for the job-details debug view. */
export interface SliceCacheInfo {
  decision?: 'hit' | 'miss';
  reason?: string | null;
  at?: string;
  cache_key?: string | null;
  source_content_hash?: string | null;
  sliced_version_id?: number | null;
  cached_file_id?: FileId | null;
  cached_file_hash?: string | null;
  preset_content_hash_stored?: string | null;
  preset_content_hash_current?: string | null;
  slicer_version_stored?: string | null;
  slicer_version_current?: string | null;
  stale?: boolean | null;
  stale_reasons?: string[];
  gate?: 'laminus_down' | null;   // claimed on this version while Laminus was down
  policy?: 'use_latest' | 'pin_cached' | null;
  save?: {
    outcome: 'saved' | 'duplicate' | 'failed';
    sliced_version_id: number | null;
    cache_key: string | null;
    file_id: FileId | null;
    error: string | null;
    at: string;
  };
}

export type LowStockWarning = Schemas['SpoolWarningOut'];

export type ApiSliceFailure = Schemas['SliceFailureOut'];

/** Whether the printer's loaded filament satisfies the job's ask right now, and if not why (one line per slot that does not). */
export type FilamentMatch = Schemas['FilamentMatchOut'];

// `filament_map` is a free-form JSON list in the OpenAPI schema.
export type ApiJobPrinterConfig = Refine<Schemas['JobPrinterConfigOut'], { filament_map: FilamentMapEntry[] | null }>;

// `unmatched_filaments` is a free-form object in the OpenAPI schema; `printer_configs` and `model_targets` carry narrowed members.
export type ApiJobDetails = Refine<Schemas['JobDetailsOut'], JobJson & {
  model_targets: ApiModelTarget[];
  unmatched_filaments: Record<string, number[]>;
  printer_configs: ApiJobPrinterConfig[];
}>;

/** Build the URL that serves a plate's embedded thumbnail via the files API. */
export function plateThumbnailUrl(fileId: FileId, thumbnailPath: string | null | undefined): string | null {
  if (!thumbnailPath) return null;
  const filename = thumbnailPath.replace(/\\/g, '/').split('/').pop();
  if (!filename) return null;
  return withKeyParam(`/api/v1/files/${fileId}/thumbnails/${filename}`);
}

const request = makeRequest(statusAndText);

export async function uploadFile(file: File, folder?: string): Promise<ApiUploadedFile> {
  const body = new FormData();
  body.append('file', file);
  if (folder) body.append('folder', folder);
  return uploadForm('/api/v1/files/upload', body, statusAndText);
}

export async function getFilePlates(fileId: FileId): Promise<ApiPlate[]> {
  const body = await request<Schemas['FilePlatesOut']>(api.GET('/api/v1/files/{file_id}/plates', { params: { path: { file_id: fileId } } }));
  return body.plates;
}

export async function getModelFilaments(fileId: FileId): Promise<ModelFilament[]> {
  return request(api.GET('/api/v1/files/{file_id}/model-filaments', { params: { path: { file_id: fileId } } }));
}

export type EmbeddedSetting = Schemas['EmbeddedSettingOut'];

/** A slicer setting a job or printer may override. Precedence when slicing: job > the 3MF's own changes > printer. */
export type OverrideSetting = Schemas['OverrideSettingOut'];

export async function getOverrideSettings(): Promise<OverrideSetting[]> {
  return request(api.GET('/api/v1/jobs/override-settings'));
}

export async function getEmbeddedSettings(fileId: FileId): Promise<EmbeddedSetting[]> {
  return request(api.GET('/api/v1/files/{file_id}/embedded-settings', { params: { path: { file_id: fileId } } }));
}

/** BIZ-385: what the slicing provider will rename / remap / clamp / drop among the file's own settings. */
/** A setting of the uploaded file the slicing provider rewrites before slicing (BIZ-385). */
export type SettingTranslation = Schemas['SettingTranslationOut'];

export async function getSettingTranslations(fileId: FileId): Promise<SettingTranslation[]> {
  return request(api.GET('/api/v1/files/{file_id}/setting-translations', { params: { path: { file_id: fileId } } }));
}

export async function getPrinterProfiles(printerId: PrinterId, fileId?: FileId | null): Promise<PrinterProfiles> {
  return request(api.GET('/api/v1/printers/{printer_id}/profiles', { params: { path: { printer_id: printerId }, query: fileId == null ? {} : { file_id: fileId } } }));
}

/** The presets that fit a machine profile the printer isn't saved with yet (a nozzle being chosen in its editor). */
export async function getDraftPrinterProfiles(printerId: PrinterId, machineProfile: string, providerId: string | null): Promise<PrinterProfiles> {
  return request(api.GET('/api/v1/printers/{printer_id}/profiles', { params: { path: { printer_id: printerId },
    query: { machine_profile: machineProfile, ...(providerId ? { provider_plugin_id: providerId } : {}) } } }));
}

export async function createJob(body: {
  name?: string;
  uploaded_file_id: FileId;
  plate_number: number;
  printer_configs: PrinterConfigInput[];
  model_targets?: ModelTargetInput[];
  order_id?: OrderId | null;
  project_id?: ProjectId | null;
  overrides?: Record<string, string> | null;
  save_slice?: boolean;
  save_slice_name?: string | null;
  /** Pre-sliced file with unknown machine eligibility: the user confirmed it fits the chosen printers (BIZ-263). */
  confirm_unknown_eligibility?: boolean;
  /** Wait for a release if slicing returns a warning. Omitted = the project's setting, on without a project. */
  hold_on_warning?: boolean;
}): Promise<ApiJobOut> {
  return request(api.POST('/api/v1/jobs', { body }));
}

/** Every job, in queue order (all statuses). */
export async function listJobs(): Promise<ApiJob[]> {
  return request(api.GET('/api/v1/jobs'));
}

export type ApiHistoryJob = Schemas['JobHistoryOut'];

/** Finished, cancelled and failed jobs, newest first, with their file and project names. */
export async function listJobHistory(limit: number, status?: string): Promise<ApiHistoryJob[]> {
  return request(api.GET('/api/v1/jobs/history', { params: { query: { limit, ...(status ? { status } : {}) } } }));
}

/** Attach an existing job to a project, or detach it with null (a job moves between projects only via null first). */
export async function setJobProject(jobId: JobId, projectId: ProjectId | null): Promise<ApiJobOut> {
  return request(api.PATCH('/api/v1/jobs/{job_id}/project', { params: { path: { job_id: jobId } }, body: { project_id: projectId } }));
}

/** Flag a job to keep its slice in the library (saved right away if it's already sliced), or stop a pending save. */
export async function setJobSaveSlice(jobId: JobId, saveSlice: boolean, name?: string | null): Promise<ApiJobOut> {
  return request(api.PATCH('/api/v1/jobs/{job_id}/save-slice', { params: { path: { job_id: jobId } }, body: { save_slice: saveSlice, name: name || null } }));
}

export type OverrideChange = Schemas['SettingChangeOut'];
export type OverrideCheck = Schemas['OverrideCheckOut'];

export async function checkOverrides(body: {
  uploaded_file_id: FileId;
  printer_id: PrinterId;
  print_profile: string;
  filament_profile?: string | null;
  filament_color?: string | null;
  /** The job overrides picked so far, so the check compares against what will really be sliced. */
  overrides?: Record<string, string> | null;
}): Promise<OverrideCheck> {
  return request(api.POST('/api/v1/jobs/check-overrides', { body }));
}

export type QueueConfig = Schemas['QueueConfigOut'];

let _configRead: Promise<QueueConfig> | null = null;

/** The queue settings. Callers that ask while a read is under way share it (Settings → Print defaults has a section per setting). */
export function getQueueConfig(): Promise<QueueConfig> {
  if (_configRead) return _configRead;
  const read: Promise<QueueConfig> = request<QueueConfig>(api.GET('/api/v1/settings/queue'))
    .finally(() => { if (_configRead === read) _configRead = null; });
  _configRead = read;
  return read;
}

/** Save some queue settings. A read still under way may predate the save, so nobody joins it once the save is done. */
async function putQueueConfig(body: RequestSchemas['QueueConfigIn']): Promise<QueueConfig> {
  try { return await request<QueueConfig>(api.PUT('/api/v1/settings/queue', { body })); }
  finally { _configRead = null; }
}

export const saveQueueConfig = (body: Partial<QueueConfig>): Promise<QueueConfig> => putQueueConfig(body);

/** BIZ-414: when Themis puts a printer on hold by itself. `hold_alarm_severity: 'off'` switches alarm holds off. */
export interface HoldSettingsIn {
  hold_alarm_severity?: NonNullable<QueueConfig['hold_alarm_severity']> | 'off';
  hold_on_print_halt?: boolean;
  hold_offline_minutes?: number;
  hold_on_external_use?: boolean;
}

export const saveHoldSettings = (body: HoldSettingsIn): Promise<QueueConfig> => putQueueConfig(body);

export interface PowerBudgetIn {
  max_heating_printers?: number;
  max_heating_watts?: number;
  heating_timeout_minutes?: number;
}

export const savePowerBudget = (body: PowerBudgetIn): Promise<QueueConfig> => putQueueConfig(body);

export function useQueueConfig(): { config: QueueConfig | null; refetch: () => void; status: LoadStatus; error: string | null } {
  const { data: config, refetch, status, error } = useResource<QueueConfig | null>(getQueueConfig, null);
  return { config, refetch, status, error };
}

export async function getQueue(): Promise<ApiJob[]> {
  return request(api.GET('/api/v1/queue'));
}

export async function cancelJob(jobId: JobId): Promise<ApiJobOut> {
  return request(api.POST('/api/v1/jobs/{job_id}/cancel', { params: { path: { job_id: jobId } } }));
}

export async function unblockJob(jobId: JobId): Promise<ApiJobOut> {
  return request(api.POST('/api/v1/jobs/{job_id}/unblock', { params: { path: { job_id: jobId } } }));
}

export async function releaseWarningHold(jobId: JobId): Promise<ApiJobOut> {
  return request(api.POST('/api/v1/jobs/{job_id}/release-warning-hold', { params: { path: { job_id: jobId } } }));
}

export async function reorderJob(
  jobId: JobId,
  action: 'promote' | 'demote' | 'front' | 'back',
): Promise<ApiJobOut> {
  return request<ApiJobOut>(api.POST('/api/v1/jobs/{job_id}/reorder', { params: { path: { job_id: jobId } }, body: { action } }));
}

export async function updateJobConfigs(
  jobId: JobId,
  configs: PrinterConfigInput[],
  overrides?: Record<string, string> | null,
  modelTargets: ModelTargetInput[] = [],
): Promise<ApiJobOut> {
  return request(api.PATCH('/api/v1/jobs/{job_id}/configs', { params: { path: { job_id: jobId } }, body: { printer_configs: configs, model_targets: modelTargets, overrides: overrides ?? null } }));
}

export async function getJobDetails(jobId: JobId): Promise<ApiJobDetails> {
  return request(api.GET('/api/v1/jobs/{job_id}/details', { params: { path: { job_id: jobId } } }));
}

export async function setJobName(jobId: JobId, name: string | null): Promise<ApiJobOut> {
  return request(api.PATCH('/api/v1/jobs/{job_id}/name', { params: { path: { job_id: jobId } }, body: { name } }));
}

export async function reprintJob(jobId: JobId): Promise<ApiJobOut> {
  return request(api.POST('/api/v1/jobs/{job_id}/reprint', { params: { path: { job_id: jobId } } }));
}

export async function setJobCost(jobId: JobId, filamentCost: number | null): Promise<ApiJobOut> {
  return request(api.PATCH('/api/v1/jobs/{job_id}/cost', { params: { path: { job_id: jobId } }, body: { filament_cost: filamentCost } }));
}

export async function setJobSchedule(jobId: JobId, notBefore: string | null): Promise<ApiJobOut> {
  return request(api.PATCH('/api/v1/jobs/{job_id}/schedule', { params: { path: { job_id: jobId } }, body: { not_before: notBefore } }));
}

export async function getSliceFailures(jobId: JobId): Promise<ApiSliceFailure[]> {
  return request(api.GET('/api/v1/jobs/{job_id}/slice-failures', { params: { path: { job_id: jobId } } }));
}

export async function verifySlice(
  jobId: JobId,
  printerId: PrinterId,
): Promise<Schemas['VerifySliceOut']> {
  return request(api.POST('/api/v1/jobs/{job_id}/verify-slice', { params: { path: { job_id: jobId } }, body: { printer_id: printerId } }));
}

export async function completeJobManually(
  jobId: JobId,
  printerId: PrinterId,
): Promise<ApiJobOut> {
  return request(api.POST('/api/v1/jobs/{job_id}/complete-manually', { params: { path: { job_id: jobId } }, body: { printer_id: printerId } }));
}

export async function markJobOutcome(
  jobId: JobId,
  failures: { project_item_id: ProjectItemId; quantity_failed: number }[],
): Promise<Pick<Schemas['JobOutcomeOut'], 'failures'>> {
  return request(api.PUT('/api/v1/jobs/{job_id}/outcome', { params: { path: { job_id: jobId } }, body: { failures } }));
}

export type JobResultsOut = Schemas['JobResultsOut'];

const resultsRequest = makeRequest(e => {
  const body = (e.json as { detail?: unknown } | null | undefined) ?? null;
  return new Error(typeof body?.detail === 'string' ? body.detail : `${e.status} ${e.statusText}`);
});

/** Report (or correct) what came off a finished project plate after it was cleared; failed parts are requeued. A 409 carries the reason in `detail`. */
/** Report (or correct) a finished plate later, from History: a plate-map closeout (BIZ-404). */
export async function reportJobResults(jobId: JobId, closeout: Closeout): Promise<JobResultsOut> {
  return resultsRequest(api.POST('/api/v1/jobs/{job_id}/results', { params: { path: { job_id: jobId } }, body: closeout }));
}

/** What the closeout dialog needs about a finished job (its parts and plate map), for a report given from History. */
export function getJobPlateResults(jobId: JobId): Promise<PlateResults> {
  return request(api.GET('/api/v1/jobs/{job_id}/plate-results', { params: { path: { job_id: jobId } } }));
}

/** The plate image saved when the job's closeout recorded a failure (an <img> source: the key rides as ?key=). */
export const closeoutSnapshotUrl = (jobId: JobId) => withKeyParam(`/api/v1/jobs/${jobId}/closeout/snapshot`);

export async function reorderQueue(
  positions: { job_id: JobId; queue_position: number }[],
): Promise<ApiJob[]> {
  return request(api.PATCH('/api/v1/queue/reorder', { body: { positions } }));
}

/** Merge a partial WS job frame over its row. The frames carry no `updated_at`, but a status change bumps it server-side and
 *  the queue measures the start grace window (`needsPlateClear`) from it, so a changed (or new) status is stamped now. */
export function mergeJobFrame(prev: ApiJob | undefined, update: Partial<ApiJob>, now: () => string = () => new Date().toISOString()): ApiJob {
  const merged = { ...(prev ?? {} as ApiJob), ...update } as ApiJob;
  return update.status !== undefined && update.status !== prev?.status ? { ...merged, updated_at: now() } : merged;
}

export function useQueue(): { jobs: ApiJob[]; refetch: () => void; status: LoadStatus; error: string | null } {
  const { data: jobs, setData: setJobs, refetch, status, error } = useResource<ApiJob[]>(getQueue, []);

  useEffect(() => {
    // After a reconnect, refetch: frames sent while the socket was down are gone.
    return openLiveSocket((e) => {
      try {
        const msg = parseWsMessage(e);
        if (!msg) return;
        if (msg.type === 'queue_update' && Array.isArray(msg.data)) {
          // Merge status/position updates so enriched fields (materials, eligible_printers) survive
          const updates = msg.data.filter(u => typeof u === 'object' && u !== null);   // a stray entry must not throw inside the state update
          setJobs(prev => {
            const prevMap = new Map(prev.map(j => [j.id, j]));
            return updates.map(u => mergeJobFrame(prevMap.get(u.id), u));
          });
        } else if (msg.type === 'job_update' && typeof msg.data.id === 'number') {
          const update = msg.data as ApiJob;   // a partial job (id, status, printer, position, project): merged over the row, or added as sent if new
          setJobs(prev => {
            const idx = prev.findIndex(j => j.id === update.id);
            if (update.status === 'cancelled' || update.status === 'complete') {
              return prev.filter(j => j.id !== update.id);
            }
            if (idx === -1) return [...prev, mergeJobFrame(undefined, update)];
            return prev.map(j => (j.id === update.id ? mergeJobFrame(j, update) : j));
          });
        }
      } catch {
        // ignore malformed frames
      }
    }, refetch);
  }, [refetch, setJobs]);

  return { jobs, refetch, status, error };
}

// File plate metadata, fetched once per file and shared: every reader re-renders when a file's plates arrive.
const _plateCache = new Map<FileId, ApiPlate[]>();
const _filenameCache = new Map<FileId, string>();
const _platesLoading = new Set<FileId>();
const _plateListeners = new Set<() => void>();
let _platesVersion = 0;

function loadPlates(id: FileId) {
  if (_plateCache.has(id) || _platesLoading.has(id)) return;
  _platesLoading.add(id);
  request<Schemas['FilePlatesOut']>(api.GET('/api/v1/files/{file_id}/plates', { params: { path: { file_id: id } } }))
    .then(body => {
      _plateCache.set(id, body.plates);
      _filenameCache.set(id, body.filename);
      _platesVersion++;
      _plateListeners.forEach(l => l());
    })
    .catch(console.error)
    .finally(() => _platesLoading.delete(id));      // a failed one is asked for again the next time the file is shown
}

function subscribePlates(l: () => void) {
  _plateListeners.add(l);
  return () => { _plateListeners.delete(l); };
}

export function useFilePlates(fileIds: FileId[]): {
  getPlate: (fileId: FileId, plateNumber: number) => ApiPlate | null;
  getFileName: (fileId: FileId) => string | null;
} {
  const version = useSyncExternalStore(subscribePlates, () => _platesVersion);

  useEffect(() => { fileIds.forEach(loadPlates); }, [fileIds.join(',')]); // eslint-disable-line react-hooks/exhaustive-deps

  // New functions only when some file's plates arrived, so a memo that lists them recomputes then and not on every render.
  return useMemo(() => ({
    getPlate: (fileId: FileId, plateNumber: number) =>
      _plateCache.get(fileId)?.find(p => p.plate_number === plateNumber) ?? null,
    getFileName: (fileId: FileId) => _filenameCache.get(fileId) ?? null,
  }), [version]); // eslint-disable-line react-hooks/exhaustive-deps
}
