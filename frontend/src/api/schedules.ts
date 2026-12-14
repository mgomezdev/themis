// BIZ-403: printer availability schedules — daily windows whose start/end events switch assigned printers' queue on/off.
import { api, makeRequest, validationDetailOrStatus } from './client';
import type { Schemas } from './schemaTypes';
import { asPrinterId } from './ids';

export type Schedule = Schemas['ScheduleOut'];
export type ScheduleInput = Pick<Schedule, 'name' | 'start_time' | 'end_time' | 'printer_ids'> & { apply_now: boolean };

const request = makeRequest(validationDetailOrStatus);

export const getSchedules = () => request<Schedule[]>(api.GET('/api/v1/schedules'));
const withIds = <T extends { printer_ids?: number[] }>(b: T) =>
  ({ ...b, printer_ids: b.printer_ids?.map(asPrinterId) });

export const createSchedule = (body: ScheduleInput) => request<Schedule>(api.POST('/api/v1/schedules', { body: withIds(body) }));
export const updateSchedule = (id: number, body: Partial<ScheduleInput>) =>
  request<Schedule>(api.PATCH('/api/v1/schedules/{schedule_id}', { params: { path: { schedule_id: id } }, body: withIds(body) }));
export const deleteSchedule = (id: number) =>
  request<{ deleted: number }>(api.DELETE('/api/v1/schedules/{schedule_id}', { params: { path: { schedule_id: id } } }));
export const resumeSchedule = (printerId: number, applyNow: boolean) =>
  request<Schemas['ScheduleResumeOut']>(api.POST('/api/v1/printers/{printer_id}/schedule/resume', {
    params: { path: { printer_id: asPrinterId(printerId) } }, body: { apply_now: applyNow } }));
