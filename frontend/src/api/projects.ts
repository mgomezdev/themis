import type { FilamentAsk } from '../lib/filamentAsk';
import type { ProjectStage } from './customers';
import { useCallback, useEffect, useState } from 'react';
import { apiFetch } from './client';
import type { Refine, Schemas } from './schemaTypes';

async function request<T>(url: string, init?: RequestInit): Promise<T> {
  const resp = await apiFetch(url, init);
  if (!resp.ok) {
    const text = await resp.text().catch(() => resp.statusText);
    throw new Error(`${resp.status} ${text}`);
  }
  return resp.json();
}

const json = (method: string, body: unknown): RequestInit => ({
  method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
});

// `min_bed_mm` is free-form JSON in the OpenAPI schema; `kind` (BIZ-356) and `pack_rule` are strings the client narrows. The filament ask is
// manufacturer / type / subtype / color: null = undefined (matches anything); subtype "any" is a real value.
export type ProjectItem = Refine<Schemas['ProjectItemOut'], {
  min_bed_mm: { x: number; y: number; z?: number } | null;
  kind: 'stl' | '3mf_object' | '3mf_plate' | 'gcode';
  pack_rule: 'split' | 'together' | 'solo' | 'locked';
}>;

export type ProjectLink = Schemas['ProjectLinkOut'];

/** Filament + machine time + labour + bought-in parts, at the *current* rates (see Settings → Costs). */
export type ProjectCosts = Schemas['ProjectCostsOut'];

export type ProjectPart = Schemas['ProjectPartOut'];   // `unit_cost`: cost of one unit; the parts expense is quantity × unit_cost

export type PaymentStatus = 'unpaid' | 'partial' | 'paid';

// `order_type` is "internal" | "customer"; `payment_status` and `stage` are strings the client narrows.
export type Project = Refine<Schemas['ProjectOut'], {
  payment_status: PaymentStatus;
  stage: ProjectStage;
  items: ProjectItem[];
}>;

export type GenerateOut = Schemas['GenerateOut'];

export interface ProjectCreate {
  name: string;
  customer?: string;
  order_type?: string;
  on_hold?: boolean;
  due_date?: string | null;
  notes?: string | null;
  source_app?: string | null;
  source_user?: string | null;
  source_layout_id?: number | null;
  amount_paid?: number | null;
  price?: number | null;
  payment_status?: PaymentStatus;
  price_visible?: boolean;
  customer_id?: number | null;
}

export interface ProjectItemCreate extends Partial<FilamentAsk> {
  file_id: number;
  quantity: number;
  sort_order?: number;
  group_id?: number;              // a print group of the project (BIZ-360 move; BIZ-363 create, default: the Default Group)
  /** BIZ-356: what of the file the item is (create only; omitted = inferred from the file) and its packing rule. */
  kind?: 'stl' | '3mf_object' | '3mf_plate' | 'gcode';
  source_ref?: string | null;
  pack_rule?: 'split' | 'together' | 'solo' | 'locked';
}

/** One eligibility entry of a print group: a PrinterTargetPicker key and its process profile ("" = Printer default). */
export interface ProjectGroupTarget {
  target_key: string;
  process_profile: string;
}

/** A print group (BIZ-360): its items print on its targets, packed for its envelope (null = auto), in group order. `overrides` are slicer
 *  setting overrides copied onto the group's future jobs (they win over the printer's own); free-form JSON in the OpenAPI schema. */
export type ProjectGroup = Refine<Schemas['GroupOut'], { overrides: Record<string, string> | null }>;

export interface ProjectGroupPatch {
  name?: string;
  envelope_x?: number | null;
  envelope_y?: number | null;
  mix_colours?: boolean;
  targets?: ProjectGroupTarget[];
  strategy?: 'fixed' | 'pool';
  max_parts?: number | null;
  overrides?: Record<string, string> | null;   // null/{} clears
}

/** One reported failure (BIZ-364): what failed where and when, and what happened to the failed parts (`resolution`: requeued | held | reprinted | dropped). */
export type ProjectFailure = Schemas['FailureOut'];

export const listProjectFailures = (projectId: number) => request<ProjectFailure[]>(`/api/v1/projects/${projectId}/failures`);
export const resolveHeldParts = (projectId: number, itemId: number, action: 'reprint' | 'drop') =>
  request<Schemas['HeldResolvedOut']>(`/api/v1/projects/${projectId}/items/${itemId}/held`, json('POST', { action }));

export const listProjectGroups = (projectId: number) => request<ProjectGroup[]>(`/api/v1/projects/${projectId}/groups`);
export const createProjectGroup = (projectId: number, name: string) =>
  request<ProjectGroup>(`/api/v1/projects/${projectId}/groups`, json('POST', { name }));
export const patchProjectGroup = (projectId: number, groupId: number, body: ProjectGroupPatch) =>
  request<ProjectGroup>(`/api/v1/projects/${projectId}/groups/${groupId}`, json('PATCH', body));
export const orderProjectGroups = (projectId: number, groupIds: number[]) =>
  request<ProjectGroup[]>(`/api/v1/projects/${projectId}/groups/order`, json('PUT', { group_ids: groupIds }));
export async function deleteProjectGroup(projectId: number, groupId: number): Promise<void> {
  const resp = await apiFetch(`/api/v1/projects/${projectId}/groups/${groupId}`, { method: 'DELETE' });   // 204: no body
  if (!resp.ok) throw new Error(`${resp.status} ${await resp.text().catch(() => resp.statusText)}`);
}

export const getProjects = () => request<Project[]>('/api/v1/projects');
export const getProject = (id: number) => request<Project>(`/api/v1/projects/${id}`);
export const createProject = (body: ProjectCreate) =>
  request<Project>('/api/v1/projects', json('POST', body));
export const patchProject = (id: number, body: Partial<ProjectCreate>) =>
  request<Project>(`/api/v1/projects/${id}`, json('PATCH', body));
export const deleteProject = (id: number) =>
  request<Schemas['DeletedOut']>(`/api/v1/projects/${id}`, { method: 'DELETE' });
/** One Builder Review check (BIZ-363): `error` blocks queueing; `tab` is the Builder tab that fixes it. */
export type ReviewCheck = Refine<Schemas['ReviewCheckOut'], {
  level: 'error' | 'note' | 'ok';
  tab: 'details' | 'items' | 'groups';
}>;

/** `open`: errors still open; "Queue project" waits for 0. */
export type ProjectReview = Refine<Schemas['ReviewOut'], { checks: ReviewCheck[] }>;

export const getProjectReview = (projectId: number) => request<ProjectReview>(`/api/v1/projects/${projectId}/review`);

export const addProjectItem = (projectId: number, body: ProjectItemCreate) =>
  request<ProjectItem>(`/api/v1/projects/${projectId}/items`, json('POST', body));
export const updateProjectItem = (
  projectId: number, itemId: number, body: Partial<ProjectItemCreate>,
) => request<ProjectItem>(`/api/v1/projects/${projectId}/items/${itemId}`, json('PUT', body));
export const deleteProjectItem = (projectId: number, itemId: number) =>
  request<Schemas['DeletedOut']>(
    `/api/v1/projects/${projectId}/items/${itemId}`, { method: 'DELETE' },
  );
export const reorderProjectItems = (
  projectId: number, items: { id: number; sort_order: number }[],
) => request<ProjectItem[]>(`/api/v1/projects/${projectId}/items/reorder`, json('PUT', items));
export interface GenerateCacheOptions {
  /** Reuse an identical earlier pack and let each job print matching cached gcode (default on server-side too). */
  allowCached?: boolean;
  /** Keep each generated job's slice in the library as cached gcode. */
  saveSlice?: boolean;
}

/** Groups of printers eligible alongside the specific ones (BIZ-357): any printer of these models, or any printer at all. */
export interface GenerateGroups {
  modelUuids?: string[];
  anyPrinter?: boolean;
}

export const generateProject = (
  projectId: number, eligiblePrinterIds: number[] = [], processPreset: string | null = null,
  cache: GenerateCacheOptions = {}, groups: GenerateGroups = {},
) => request<GenerateOut>(`/api/v1/projects/${projectId}/generate`, json('POST', {
  eligible_printer_ids: eligiblePrinterIds,
  eligible_model_uuids: groups.modelUuids ?? [],
  eligible_any_printer: groups.anyPrinter ?? false,
  process_preset: processPreset,
  allow_cached: cache.allowCached ?? true,
  save_slice: cache.saveSlice ?? false,
}));

export type ProjectJob = Schemas['ProjectJobOut'];

export const getProjectJobs = (projectId: number) =>
  request<ProjectJob[]>(`/api/v1/projects/${projectId}/jobs`);

export type ProjectShare = Schemas['ProjectShareOut'];

export const getProjectShare = (projectId: number) =>
  request<ProjectShare>(`/api/v1/projects/${projectId}/share`);
export const createOrRegenerateProjectShare = (projectId: number) =>
  request<ProjectShare>(`/api/v1/projects/${projectId}/share`, { method: 'PUT' });
export const revokeProjectShare = (projectId: number) =>
  request<ProjectShare>(`/api/v1/projects/${projectId}/share`, { method: 'DELETE' });

export interface ProjectLinkCreate {
  url: string;
  label?: string | null;
  sort_order?: number;
}

export const getProjectLinks = (projectId: number) =>
  request<ProjectLink[]>(`/api/v1/projects/${projectId}/links`);
export const addProjectLink = (projectId: number, body: ProjectLinkCreate) =>
  request<ProjectLink>(`/api/v1/projects/${projectId}/links`, json('POST', body));
export const updateProjectLink = (projectId: number, linkId: number, body: Partial<ProjectLinkCreate>) =>
  request<ProjectLink>(`/api/v1/projects/${projectId}/links/${linkId}`, json('PUT', body));
export const deleteProjectLink = (projectId: number, linkId: number) =>
  request<Schemas['DeletedOut']>(`/api/v1/projects/${projectId}/links/${linkId}`, { method: 'DELETE' });

export interface ProjectPartCreate {
  name: string;
  quantity: number;
  allocated?: boolean;
  sort_order?: number;
  unit_cost?: number | null;
}

export const getProjectParts = (projectId: number) =>
  request<ProjectPart[]>(`/api/v1/projects/${projectId}/parts`);
export const addProjectPart = (projectId: number, body: ProjectPartCreate) =>
  request<ProjectPart>(`/api/v1/projects/${projectId}/parts`, json('POST', body));
export const updateProjectPart = (projectId: number, partId: number, body: Partial<ProjectPartCreate>) =>
  request<ProjectPart>(`/api/v1/projects/${projectId}/parts/${partId}`, json('PUT', body));
export const deleteProjectPart = (projectId: number, partId: number) =>
  request<Schemas['DeletedOut']>(`/api/v1/projects/${projectId}/parts/${partId}`, { method: 'DELETE' });

export function useProjects() {
  const [projects, setProjects] = useState<Project[]>([]);
  const [tick, setTick] = useState(0);
  const refetch = useCallback(() => setTick(t => t + 1), []);
  useEffect(() => {
    let alive = true;
    getProjects().then(d => { if (alive) setProjects(d); }).catch(console.error);
    return () => { alive = false; };
  }, [tick]);
  return { projects, refetch };
}

/** What a generate queued besides jobs: pool groups wait for printers to pack their own plates (so "0 jobs" is not "nothing"). */
export function pooledGroups(result: { groups?: GenerateOut['groups'] }): number {
  return (result.groups ?? []).filter(g => g.pool || (g.pool_parts ?? 0) > 0).length;
}

/** The one-line outcome of a generate: jobs, pooled groups, or both. */
export function generateHeadline(jobCount: number, pools: number, verb: 'queued' | 'added to queue'): string {
  const jobs = `${jobCount} job${jobCount !== 1 ? 's' : ''} ${verb}`;
  const pooled = `${pools} print group${pools !== 1 ? 's' : ''} queued: each free printer packs its own plate`;
  if (pools === 0) return jobs;
  return jobCount === 0 ? pooled : `${jobs} · ${pooled}`;
}

export const generateWarnings = (result: { groups?: GenerateOut['groups'] }): string[] =>
  (result.groups ?? []).map(g => g.warning).filter((w): w is string => !!w);
