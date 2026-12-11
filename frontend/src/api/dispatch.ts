// BIZ-411: the dispatch explainer — why each printer was or wasn't picked for a job, and why a printer isn't taking work.
import { api, makeRequest, statusAndText } from './client';
import type { Schemas } from './schemaTypes';
import type { JobId, PrinterId } from './ids';

const request = makeRequest(statusAndText);

export type JobDispatch = Schemas['JobDispatchOut'];
export type PrinterDispatch = Schemas['PrinterDispatchOut'];

export function getJobDispatch(jobId: JobId): Promise<JobDispatch> {
  return request(api.GET('/api/v1/jobs/{job_id}/dispatch', { params: { path: { job_id: jobId } } }));
}

export function getPrinterDispatch(printerId: PrinterId): Promise<PrinterDispatch> {
  return request(api.GET('/api/v1/printers/{printer_id}/dispatch', { params: { path: { printer_id: printerId } } }));
}
