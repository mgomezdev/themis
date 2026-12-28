import type { FilamentAsk } from '../lib/filamentAsk';
import { useResource } from './resource';
import { api, makeRequest, statusAndText, validationDetailOrStatus } from './client';
import type { Refine, RequestSchemas, Schemas } from './schemaTypes';
import type { OrderType } from './orders';
import type { CustomerId, FileId, GroupId, ProjectId, ProjectItemId } from './ids';

const request = makeRequest(statusAndText);

// `min_bed_mm` is free-form JSON in the OpenAPI schema. The filament ask is
// manufacturer / type / subtype / color: null = undefined (matches anything); subtype "any" is a real value.
export type ProjectItem = Refine<Schemas['ProjectItemOut'], {
  min_bed_mm: { x: number; y: number; z?: number } | null;
}>;

export type ProjectLink = Schemas['ProjectLinkOut'];

/** Filament + machine time + labour + bought-in parts, at the *current* rates (see Settings → Costs). */
export type ProjectCosts = Schemas['ProjectCostsOut'];

export type ProjectPart = Schemas['ProjectPartOut'];   // `unit_cost`: cost of one unit; the parts expense is quantity × unit_cost

export type PaymentStatus = Schemas['ProjectOut']['payment_status'];

export type Project = Refine<Schemas['ProjectOut'], { items: ProjectItem[] }>;

export type GenerateOut = Schemas['GenerateOut'];

export interface ProjectCreate {
  name: string;
  customer?: string;
  order_type?: OrderType;
  on_hold?: boolean;
  hold_on_warning?: boolean;
  due_date?: string | null;
  notes?: string | null;
  source_app?: string | null;
  source_user?: string | null;
  source_layout_id?: number | null;
  amount_paid?: number | null;
  price?: number | null;
  payment_status?: PaymentStatus;
  price_visible?: boolean;
  customer_id?: CustomerId | null;
}

export interface ProjectItemCreate extends Partial<FilamentAsk> {
  file_id: FileId;
  quantity: number;
  sort_order?: number;
  group_id?: GroupId;            // a print group of the project (BIZ-360 move; BIZ-363 create, default: the Default Group)
  /** BIZ-356: what of the file the item is (create only; omitted = inferred from the file) and its packing rule. */
  kind?: 'stl' | '3mf_object' | '3mf_plate' | 'gcode';
  source_ref?: string | null;
  pack_rule?: 'split' | 'together' | 'solo' | 'locked';
}

/** One eligibility entry of a print group: a PrinterTargetPicker key and its process profile ("" = Printer default). */
export interface ProjectGroupTarget {
  target_key: string;
  process_profile: string;
  filament_profile?: string | null;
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

/** One reported failure (BIZ-364): what failed where and when, and what happened to the failed parts (`resolution`: requeued | held | reprinted | dropped | moved, with `moved_to_project_id`). */
export type ProjectFailure = Schemas['FailureOut'];

export const listProjectFailures = (projectId: ProjectId) => request<ProjectFailure[]>(api.GET('/api/v1/projects/{project_id}/failures', { params: { path: { project_id: projectId } } }));
export const resolveHeldParts = (projectId: ProjectId, itemId: ProjectItemId, action: 'reprint' | 'drop') =>
  request<Schemas['HeldResolvedOut']>(api.POST('/api/v1/projects/{project_id}/items/{item_id}/held', { params: { path: { project_id: projectId, item_id: itemId } }, body: { action } }));

/** BIZ-353: a new `planning` project from held parts (one project or several); the source releases them as "moved". */
export const createProjectFromHeld = (items: { project_id: ProjectId; item_id: ProjectItemId }[], name?: string | null) =>
  request<Schemas['ProjectOut']>(api.POST('/api/v1/projects/from-held', { body: { items, name: name || null } }));

/** BIZ-353: every project item with parts held for review, across all projects. */
export type HeldPart = Schemas['HeldPartOut'];
export const listHeldParts = () => request<HeldPart[]>(api.GET('/api/v1/projects/held-parts'));

/** A reprint preview row: what reprinting one item would carry (`source`: `snapshot` = what it printed with, `item` = its own ask). */
export type ReprintItem = Schemas['ReprintItemOut'];

export const previewReprint = (projectId: ProjectId) =>
  request<Schemas['ReprintPreviewOut']>(api.GET('/api/v1/projects/{project_id}/reprint', { params: { path: { project_id: projectId } } }));
/** A new `planning` project with the picked items, prefilled from what printed; the source is not changed. */
export const createReprint = (projectId: ProjectId, items: { item_id: ProjectItemId; quantity: number }[], name?: string | null) =>
  request<Schemas['ProjectOut']>(api.POST('/api/v1/projects/{project_id}/reprint', { params: { path: { project_id: projectId } }, body: { items, name: name || null } }));

export const listProjectGroups = (projectId: ProjectId) => request<ProjectGroup[]>(api.GET('/api/v1/projects/{project_id}/groups', { params: { path: { project_id: projectId } } }));
export const createProjectGroup = (projectId: ProjectId, name: string) =>
  request<ProjectGroup>(api.POST('/api/v1/projects/{project_id}/groups', { params: { path: { project_id: projectId } }, body: { name } }));
export const patchProjectGroup = (projectId: ProjectId, groupId: GroupId, body: ProjectGroupPatch) =>
  request<ProjectGroup>(api.PATCH('/api/v1/projects/{project_id}/groups/{group_id}', { params: { path: { project_id: projectId, group_id: groupId } }, body }));
export const orderProjectGroups = (projectId: ProjectId, groupIds: GroupId[]) =>
  request<ProjectGroup[]>(api.PUT('/api/v1/projects/{project_id}/groups/order', { params: { path: { project_id: projectId } }, body: { group_ids: groupIds } }));
export async function deleteProjectGroup(projectId: ProjectId, groupId: GroupId): Promise<void> {
  await request(api.DELETE('/api/v1/projects/{project_id}/groups/{group_id}', { params: { path: { project_id: projectId, group_id: groupId } } }));   // 204: no body
}

export const getProjects = () => request<Project[]>(api.GET('/api/v1/projects'));
export const getProject = (id: ProjectId) => request<Project>(api.GET('/api/v1/projects/{project_id}', { params: { path: { project_id: id } } }));
export const createProject = (body: ProjectCreate) =>
  request<Project>(api.POST('/api/v1/projects', { body }));
export const patchProject = (id: ProjectId, body: Partial<ProjectCreate>) =>
  request<Project>(api.PATCH('/api/v1/projects/{project_id}', { params: { path: { project_id: id } }, body }));
export const deleteProject = (id: ProjectId) =>
  request<Schemas['DeletedOut']>(api.DELETE('/api/v1/projects/{project_id}', { params: { path: { project_id: id } } }));
/** One Builder Review check (BIZ-363): `error` blocks queueing; `tab` is the Builder tab that fixes it. */
export type ReviewCheck = Schemas['ReviewCheckOut'];

/** `open`: errors still open; "Queue project" waits for 0. */
export type ProjectReview = Refine<Schemas['ReviewOut'], { checks: ReviewCheck[] }>;

export const getProjectReview = (projectId: ProjectId) => request<ProjectReview>(api.GET('/api/v1/projects/{project_id}/review', { params: { path: { project_id: projectId } } }));

export const addProjectItem = (projectId: ProjectId, body: ProjectItemCreate) =>
  request<ProjectItem>(api.POST('/api/v1/projects/{project_id}/items', { params: { path: { project_id: projectId } }, body }));
/** Keep the project's STLs as parts of the part library: one new part per file that is none yet. */
export const saveProjectParts = (projectId: ProjectId) =>
  makeRequest(validationDetailOrStatus)<Schemas['SavedPartsOut']>(api.POST('/api/v1/projects/{project_id}/items/save-parts', { params: { path: { project_id: projectId } } }));
export const updateProjectItem = (
  projectId: ProjectId, itemId: ProjectItemId, body: Partial<ProjectItemCreate>,
) => request<ProjectItem>(api.PUT('/api/v1/projects/{project_id}/items/{item_id}', { params: { path: { project_id: projectId, item_id: itemId } }, body }));
export const deleteProjectItem = (projectId: ProjectId, itemId: ProjectItemId) =>
  request<Schemas['DeletedOut']>(api.DELETE('/api/v1/projects/{project_id}/items/{item_id}', { params: { path: { project_id: projectId, item_id: itemId } } }));
export const reorderProjectItems = (
  projectId: ProjectId, items: { id: ProjectItemId; sort_order: number }[],
) => request<ProjectItem[]>(api.PUT('/api/v1/projects/{project_id}/items/reorder', { params: { path: { project_id: projectId } }, body: items }));
export interface GenerateCacheOptions {
  /** Reuse an identical earlier pack and let each job print matching cached gcode (default on server-side too). */
  allowCached?: boolean;
  /** Only copies not yet printed, queued, printing or held. */
  onlyRemaining?: boolean;
}

/** Groups of printers eligible alongside the specific ones (BIZ-357): any printer of these models, or any printer at all. */
export interface GenerateGroups {
  modelUuids?: string[];
  anyPrinter?: boolean;
}

export const generateProject = (
  projectId: ProjectId, eligiblePrinterIds: number[] = [], processPreset: string | null = null,
  cache: GenerateCacheOptions = {}, groups: GenerateGroups = {},
) => request<GenerateOut>(api.POST('/api/v1/projects/{project_id}/generate', {
  params: { path: { project_id: projectId } },
  body: {
    eligible_printer_ids: eligiblePrinterIds,
    eligible_model_uuids: groups.modelUuids ?? [],
    eligible_any_printer: groups.anyPrinter ?? false,
    process_preset: processPreset,
    allow_cached: cache.allowCached ?? true,
    ...(cache.onlyRemaining ? { only_remaining: true } : {}),
  },
}));

export type ProjectJob = Schemas['ProjectJobOut'];

export const getProjectJobs = (projectId: ProjectId) =>
  request<ProjectJob[]>(api.GET('/api/v1/projects/{project_id}/jobs', { params: { path: { project_id: projectId } } }));

export type ProjectShare = Schemas['ProjectShareOut'];

export const getProjectShare = (projectId: ProjectId) =>
  request<ProjectShare>(api.GET('/api/v1/projects/{project_id}/share', { params: { path: { project_id: projectId } } }));
export const createOrRegenerateProjectShare = (projectId: ProjectId) =>
  request<ProjectShare>(api.PUT('/api/v1/projects/{project_id}/share', { params: { path: { project_id: projectId } } }));
export const revokeProjectShare = (projectId: ProjectId) =>
  request<ProjectShare>(api.DELETE('/api/v1/projects/{project_id}/share', { params: { path: { project_id: projectId } } }));

export type ProjectLinkCreate = RequestSchemas['ProjectLinkCreate'];

export const getProjectLinks = (projectId: ProjectId) =>
  request<ProjectLink[]>(api.GET('/api/v1/projects/{project_id}/links', { params: { path: { project_id: projectId } } }));
export const addProjectLink = (projectId: ProjectId, body: ProjectLinkCreate) =>
  request<ProjectLink>(api.POST('/api/v1/projects/{project_id}/links', { params: { path: { project_id: projectId } }, body }));
export const updateProjectLink = (projectId: ProjectId, linkId: number, body: Partial<ProjectLinkCreate>) =>
  request<ProjectLink>(api.PUT('/api/v1/projects/{project_id}/links/{link_id}', { params: { path: { project_id: projectId, link_id: linkId } }, body }));
export const deleteProjectLink = (projectId: ProjectId, linkId: number) =>
  request<Schemas['DeletedOut']>(api.DELETE('/api/v1/projects/{project_id}/links/{link_id}', { params: { path: { project_id: projectId, link_id: linkId } } }));

export type ProjectPartCreate = RequestSchemas['ProjectPartCreate'];

export const getProjectParts = (projectId: ProjectId) =>
  request<ProjectPart[]>(api.GET('/api/v1/projects/{project_id}/parts', { params: { path: { project_id: projectId } } }));
export const addProjectPart = (projectId: ProjectId, body: ProjectPartCreate) =>
  request<ProjectPart>(api.POST('/api/v1/projects/{project_id}/parts', { params: { path: { project_id: projectId } }, body }));
export const updateProjectPart = (projectId: ProjectId, partId: number, body: Partial<ProjectPartCreate>) =>
  request<ProjectPart>(api.PUT('/api/v1/projects/{project_id}/parts/{part_id}', { params: { path: { project_id: projectId, part_id: partId } }, body }));
export const deleteProjectPart = (projectId: ProjectId, partId: number) =>
  request<Schemas['DeletedOut']>(api.DELETE('/api/v1/projects/{project_id}/parts/{part_id}', { params: { path: { project_id: projectId, part_id: partId } } }));

/** Where a file from a printer goes (BIZ-392): an existing project, or a new one created with that name. */
export type ProjectTarget = { kind: 'existing'; projectId: ProjectId } | { kind: 'new'; name: string };

/** Add a library file to a project as `quantity` items: creates the project first when the target is a new one
 *  (`onCreated` hears its id before the item is added, so a retry after a failed add can reuse it). Returns the project id. */
export async function addFileToProject(fileId: FileId, target: ProjectTarget, quantity: number,
                                       onCreated?: (projectId: ProjectId) => void): Promise<number> {
  let projectId: ProjectId;
  if (target.kind === 'existing') projectId = target.projectId;
  else {
    projectId = (await createProject({ name: target.name.trim() })).id;
    onCreated?.(projectId);
  }
  await addProjectItem(projectId, { file_id: fileId, quantity });
  return projectId;
}

export function useProjects() {
  const { data: projects, refetch, status, error } = useResource<Project[]>(getProjects, []);
  return { projects, refetch, status, error };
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
