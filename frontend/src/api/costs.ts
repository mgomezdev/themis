import { api, makeRequest, validationDetailOrStatus } from './client';
import type { Schemas } from './schemaTypes';
import type { ProjectId } from './ids';

/** Shop-wide hourly rates behind every project's expenses; applied live, so a change re-prices past jobs. */
export type CostConfig = Schemas['CostConfigModel'];

export type ProjectLabor = Schemas['LaborOut'];   // `logged_on` is YYYY-MM-DD

const request = makeRequest(validationDetailOrStatus);

export const getCostConfig = () => request<CostConfig>(api.GET('/api/v1/settings/costs'));
export const saveCostConfig = (cfg: CostConfig) => request<CostConfig>(api.PUT('/api/v1/settings/costs', { body: cfg }));

export const listLabor = (projectId: ProjectId) => request<ProjectLabor[]>(api.GET('/api/v1/projects/{project_id}/labor', { params: { path: { project_id: projectId } } }));
export const addLabor = (projectId: ProjectId, body: { minutes: number; logged_on?: string; note?: string | null }) =>
  request<ProjectLabor>(api.POST('/api/v1/projects/{project_id}/labor', { params: { path: { project_id: projectId } }, body }));
export const deleteLabor = (projectId: ProjectId, laborId: number) =>
  request<Schemas['DeletedOut']>(api.DELETE('/api/v1/projects/{project_id}/labor/{labor_id}', { params: { path: { project_id: projectId, labor_id: laborId } } }));

export function fmtMinutes(m: number): string {
  const h = Math.floor(m / 60);
  const r = m % 60;
  return h > 0 ? (r ? `${h}h ${r}m` : `${h}h`) : `${r}m`;
}
