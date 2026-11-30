import type { FilamentAsk } from '../lib/filamentAsk';
import { useState, useEffect, useCallback } from 'react';
import { apiFetch, withKeyParam, openLiveSocket } from './client';
import type { Refine, Schemas } from './schemaTypes';

export type ApiPlate = Schemas['PlateOut'];

export type ApiUploadedFile = Pick<Schemas['LibraryFileOut'], 'id' | 'original_filename' | 'folder' | 'plate_count'>;

export type PrinterProfiles = Schemas['PrinterProfilesOut'];

// The 3MF's colour and type are free-form in the OpenAPI schema (`JsonValue`).
export type ModelFilament = Refine<Schemas['ModelFilamentOut'], { color: string; type: string }>;

/** One model colour of a multi-material job: pinned to a tool (`tool_index`) or an ask matched against the printer's slots. */
export type FilamentMapEntry = { model_filament: number; tool_index: number | null } & FilamentAsk;

export interface PrinterConfigInput extends Partial<FilamentAsk> {
  printer_id: number;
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
  | 'created_at' | 'updated_at' | 'save_slice' | 'save_slice_name' | 'allow_cached_slice' | 'sliced_version_id' | 'slice_cache_info';
type QueueRow = Refine<Schemas['QueueJobOut'], Pick<JobJson, 'slice_cache_info'> & { model_targets: ApiModelTarget[] }>;

/**
 * One job as the screens read it. The backend returns three shapes: `/queue` rows (`QueueJobOut`: block reason, pool, low-stock
 * warning, no estimates/project), `/jobs` rows (`JobListOut`) and the job mutations (`JobOut`, no materials/eligible printers), so
 * only the keys they share are required. The Queue screen also reads `project_id`, `not_before` and `estimate_*` from `/queue`
 * rows, which the backend never sends there (undefined at runtime: see the BEHAVIOUR note in the F2 report).
 */
export type ApiJob = Pick<JobRow, JobCommonKey> & Partial<Omit<JobRow, JobCommonKey>> & Partial<Pick<QueueRow, 'block_reason' | 'pool_group_id' | 'low_stock_warning'>>;

/** What the job mutations (`POST /jobs`, cancel, schedule, cost, project, ...) return: the full job row, without materials or eligible printers. */
export type ApiJobOut = Refine<Schemas['JobOut'], JobJson>;

/** A pooled print group of a queued project (BIZ-362): one queue entry each idle printer packs its next plate from. */
export type QueuePool = Schemas['QueuePoolOut'];

export const getQueuePools = () => request<QueuePool[]>('/api/v1/queue/pools');

/** The latest slicing-cache decision for a job (+ the outcome of saving its slice), for the job-details debug view. */
export interface SliceCacheInfo {
  decision?: 'hit' | 'miss';
  reason?: string | null;
  at?: string;
  cache_key?: string | null;
  source_content_hash?: string | null;
  sliced_version_id?: number | null;
  cached_file_id?: number | null;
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
    file_id: number | null;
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
export function plateThumbnailUrl(fileId: number, thumbnailPath: string | null | undefined): string | null {
  if (!thumbnailPath) return null;
  const filename = thumbnailPath.replace(/\\/g, '/').split('/').pop();
  if (!filename) return null;
  return withKeyParam(`/api/v1/files/${fileId}/thumbnails/${filename}`);
}

async function request<T>(url: string, init?: RequestInit): Promise<T> {
  const resp = await apiFetch(url, init);
  if (!resp.ok) {
    const text = await resp.text().catch(() => resp.statusText);
    throw new Error(`${resp.status} ${text}`);
  }
  return resp.json();
}

export async function uploadFile(file: File, folder?: string): Promise<ApiUploadedFile> {
  const body = new FormData();
  body.append('file', file);
  if (folder) body.append('folder', folder);
  const resp = await apiFetch('/api/v1/files/upload', { method: 'POST', body });
  if (!resp.ok) {
    const text = await resp.text().catch(() => resp.statusText);
    throw new Error(`${resp.status} ${text}`);
  }
  return resp.json();
}

export async function getFilePlates(fileId: number): Promise<ApiPlate[]> {
  const body = await request<Schemas['FilePlatesOut']>(`/api/v1/files/${fileId}/plates`);
  return body.plates;
}

export async function getModelFilaments(fileId: number): Promise<ModelFilament[]> {
  return request(`/api/v1/files/${fileId}/model-filaments`);
}

export type EmbeddedSetting = Schemas['EmbeddedSettingOut'];

/** A slicer setting a job or printer may override. Precedence when slicing: job > the 3MF's own changes > printer. */
export type OverrideSetting = Refine<Schemas['OverrideSettingOut'], { kind: 'bool' | 'enum' | 'text' }>;

export async function getOverrideSettings(): Promise<OverrideSetting[]> {
  return request('/api/v1/jobs/override-settings');
}

export async function getEmbeddedSettings(fileId: number): Promise<EmbeddedSetting[]> {
  return request(`/api/v1/files/${fileId}/embedded-settings`);
}

export async function getPrinterProfiles(printerId: number, fileId?: number | null): Promise<PrinterProfiles> {
  return request(`/api/v1/printers/${printerId}/profiles${fileId == null ? '' : `?file_id=${fileId}`}`);
}

export async function createJob(body: {
  uploaded_file_id: number;
  plate_number: number;
  printer_configs: PrinterConfigInput[];
  model_targets?: ModelTargetInput[];
  order_id?: number | null;
  project_id?: number | null;
  overrides?: Record<string, string> | null;
  save_slice?: boolean;
  save_slice_name?: string | null;
  /** Pre-sliced file with unknown machine eligibility: the user confirmed it fits the chosen printers (BIZ-263). */
  confirm_unknown_eligibility?: boolean;
}): Promise<ApiJobOut> {
  return request('/api/v1/jobs', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
}

/** Every job, in queue order (all statuses). */
export async function listJobs(): Promise<ApiJob[]> {
  return request('/api/v1/jobs');
}

/** Attach an existing job to a project, or detach it with null (a job moves between projects only via null first). */
export async function setJobProject(jobId: number, projectId: number | null): Promise<ApiJobOut> {
  return request(`/api/v1/jobs/${jobId}/project`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ project_id: projectId }),
  });
}

/** Flag a job to keep its slice in the library (saved right away if it's already sliced), or stop a pending save. */
export async function setJobSaveSlice(jobId: number, saveSlice: boolean, name?: string | null): Promise<ApiJobOut> {
  return request(`/api/v1/jobs/${jobId}/save-slice`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ save_slice: saveSlice, name: name || null }),
  });
}

export type OverrideChange = Schemas['SettingChangeOut'];
export type OverrideCheck = Schemas['OverrideCheckOut'];

export async function checkOverrides(body: {
  uploaded_file_id: number;
  printer_id: number;
  print_profile: string;
  filament_profile?: string | null;
  filament_color?: string | null;
  /** The job overrides picked so far, so the check compares against what will really be sliced. */
  overrides?: Record<string, string> | null;
}): Promise<OverrideCheck> {
  return request('/api/v1/jobs/check-overrides', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
}

export type QueueConfig = Schemas['QueueConfigOut'];

export async function getQueueConfig(): Promise<QueueConfig> {
  return request('/api/v1/settings/queue');
}

export async function saveQueueConfig(body: Partial<QueueConfig>): Promise<QueueConfig> {
  return request('/api/v1/settings/queue', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
}

export function useQueueConfig(): { config: QueueConfig | null; refetch: () => void } {
  const [config, setConfig] = useState<QueueConfig | null>(null);
  const [tick, setTick] = useState(0);

  const refetch = useCallback(() => setTick(t => t + 1), []);

  useEffect(() => {
    let alive = true;
    getQueueConfig()
      .then(data => { if (alive) setConfig(data); })
      .catch(console.error);
    return () => { alive = false; };
  }, [tick]);

  return { config, refetch };
}

export async function getQueue(): Promise<ApiJob[]> {
  return request('/api/v1/queue');
}

export async function cancelJob(jobId: number): Promise<ApiJobOut> {
  return request(`/api/v1/jobs/${jobId}/cancel`, { method: 'POST' });
}

export async function unblockJob(jobId: number): Promise<ApiJobOut> {
  return request(`/api/v1/jobs/${jobId}/unblock`, { method: 'POST' });
}

export async function reorderJob(
  jobId: number,
  action: 'promote' | 'demote' | 'front' | 'back',
): Promise<ApiJobOut> {
  return request<ApiJobOut>(`/api/v1/jobs/${jobId}/reorder`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ action }),
  });
}

export async function updateJobConfigs(
  jobId: number,
  configs: PrinterConfigInput[],
  overrides?: Record<string, string> | null,
  modelTargets: ModelTargetInput[] = [],
): Promise<ApiJobOut> {
  return request(`/api/v1/jobs/${jobId}/configs`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ printer_configs: configs, model_targets: modelTargets, overrides: overrides ?? null }),
  });
}

export async function getJobDetails(jobId: number): Promise<ApiJobDetails> {
  return request(`/api/v1/jobs/${jobId}/details`);
}

export async function setJobCost(jobId: number, filamentCost: number | null): Promise<ApiJobOut> {
  return request(`/api/v1/jobs/${jobId}/cost`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ filament_cost: filamentCost }),
  });
}

export async function setJobSchedule(jobId: number, notBefore: string | null): Promise<ApiJobOut> {
  return request(`/api/v1/jobs/${jobId}/schedule`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ not_before: notBefore }),
  });
}

export async function getSliceFailures(jobId: number): Promise<ApiSliceFailure[]> {
  return request(`/api/v1/jobs/${jobId}/slice-failures`);
}

export async function verifySlice(
  jobId: number,
  printerId: number,
): Promise<Schemas['VerifySliceOut']> {
  return request(`/api/v1/jobs/${jobId}/verify-slice`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ printer_id: printerId }),
  });
}

export async function completeJobManually(
  jobId: number,
  printerId: number,
): Promise<ApiJobOut> {
  return request(`/api/v1/jobs/${jobId}/complete-manually`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ printer_id: printerId }),
  });
}

export async function markJobOutcome(
  jobId: number,
  failures: { project_item_id: number; quantity_failed: number }[],
): Promise<Pick<Schemas['JobOutcomeOut'], 'failures'>> {
  return request(`/api/v1/jobs/${jobId}/outcome`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ failures }),
  });
}

export type JobResultsOut = Schemas['JobResultsOut'];

/** Report (or correct) what came off a finished project plate after it was cleared; failed parts are requeued. A 409 carries the reason in `detail`. */
export async function reportJobResults(
  jobId: number,
  results: { project_item_id: number; quantity_failed: number }[],
): Promise<JobResultsOut> {
  const resp = await apiFetch(`/api/v1/jobs/${jobId}/results`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ results }),
  });
  if (!resp.ok) {
    const body = await resp.json().catch(() => null) as { detail?: unknown } | null;
    throw new Error(typeof body?.detail === 'string' ? body.detail : `${resp.status} ${resp.statusText}`);
  }
  return resp.json();
}

export async function reorderQueue(
  positions: { job_id: number; queue_position: number }[],
): Promise<ApiJob[]> {
  return request('/api/v1/queue/reorder', {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ positions }),
  });
}

export function useQueue(): { jobs: ApiJob[]; refetch: () => void } {
  const [jobs, setJobs] = useState<ApiJob[]>([]);
  const [tick, setTick] = useState(0);

  const refetch = useCallback(() => setTick(t => t + 1), []);

  useEffect(() => {
    let alive = true;
    getQueue()
      .then(data => { if (alive) setJobs(data); })
      .catch(console.error);
    return () => { alive = false; };
  }, [tick]);

  useEffect(() => {
    // After a reconnect, refetch: frames sent while the socket was down are gone.
    return openLiveSocket((e) => {
      try {
        const msg = JSON.parse(e.data) as { type: string; data: unknown };
        if (msg.type === 'queue_update' && Array.isArray(msg.data)) {
          // Merge status/position updates so enriched fields (materials, eligible_printers) survive
          const updates = msg.data as Array<{ id: number; status: ApiJob['status']; queue_position: number | null }>;
          setJobs(prev => {
            const prevMap = new Map(prev.map(j => [j.id, j]));
            return updates.map(u => ({ ...(prevMap.get(u.id) ?? {} as ApiJob), ...u }));
          });
        } else if (msg.type === 'job_update') {
          const update = msg.data as ApiJob;
          setJobs(prev => {
            const idx = prev.findIndex(j => j.id === update.id);
            if (update.status === 'cancelled' || update.status === 'complete') {
              return prev.filter(j => j.id !== update.id);
            }
            if (idx === -1) return [...prev, update];
            return prev.map(j => (j.id === update.id ? { ...j, ...update } : j));
          });
        }
      } catch {
        // ignore malformed frames
      }
    }, refetch);
  }, [refetch]);

  return { jobs, refetch };
}

// Cache file plate metadata to avoid repeated fetches for the same file
const _plateCache = new Map<number, ApiPlate[]>();
const _filenameCache = new Map<number, string>();
const _plateCallbacks = new Map<number, Set<() => void>>();

export function useFilePlates(fileIds: number[]): {
  getPlate: (fileId: number, plateNumber: number) => ApiPlate | null;
  getFileName: (fileId: number) => string | null;
} {
  const [, setVersion] = useState(0);

  useEffect(() => {
    const unique = [...new Set(fileIds)].filter(id => !_plateCache.has(id));
    if (unique.length === 0) return;

    unique.forEach(id => {
      if (!_plateCallbacks.has(id)) {
        _plateCallbacks.set(id, new Set());
        request<Schemas['FilePlatesOut']>(`/api/v1/files/${id}/plates`)
          .then(body => {
            _plateCache.set(id, body.plates);
            _filenameCache.set(id, body.filename);
            _plateCallbacks.get(id)?.forEach(cb => cb());
            _plateCallbacks.delete(id);
          })
          .catch(console.error);
      }
    });

    const bump = () => setVersion(v => v + 1);
    unique.forEach(id => _plateCallbacks.get(id)?.add(bump));
    return () => {
      unique.forEach(id => _plateCallbacks.get(id)?.delete(bump));
    };
  }, [fileIds.join(',')]); // eslint-disable-line react-hooks/exhaustive-deps

  return {
    getPlate: (fileId: number, plateNumber: number) => {
      const plates = _plateCache.get(fileId);
      if (!plates) return null;
      return plates.find(p => p.plate_number === plateNumber) ?? null;
    },
    getFileName: (fileId: number) => _filenameCache.get(fileId) ?? null,
  };
}
