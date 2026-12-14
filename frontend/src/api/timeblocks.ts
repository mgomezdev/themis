// BIZ-402: priority timeblocks — recurring windows in which the queue claims long jobs first.
import { api, makeRequest, validationDetailOrStatus } from './client';
import type { Schemas } from './schemaTypes';

export type Timeblock = Schemas['TimeblockOut'];
export type TimeblockInput = Pick<Timeblock, 'name' | 'days' | 'start_time' | 'end_time' | 'long_job_minutes' | 'enabled'>;

const request = makeRequest(validationDetailOrStatus);

export const getTimeblocks = () => request<Timeblock[]>(api.GET('/api/v1/timeblocks'));
export type TimeblockStatus = Schemas['TimeblockStatusOut'];
/** The block the queue applies now with its window and the waiting jobs it sorts, or null when none is active. */
export const getActiveTimeblock = () =>
  request<TimeblockStatus>(api.GET('/api/v1/timeblocks/active')).then(r => (r.active ? r : null));
export const createTimeblock = (body: TimeblockInput) => request<Timeblock>(api.POST('/api/v1/timeblocks', { body }));
export const updateTimeblock = (id: number, body: Partial<TimeblockInput>) =>
  request<Timeblock>(api.PATCH('/api/v1/timeblocks/{block_id}', { params: { path: { block_id: id } }, body }));
export const deleteTimeblock = (id: number) =>
  request<{ deleted: number }>(api.DELETE('/api/v1/timeblocks/{block_id}', { params: { path: { block_id: id } } }));
