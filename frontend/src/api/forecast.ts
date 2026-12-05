// BIZ-397: the fleet timeline — a forecast lane per printer, and a job's planned printer.
import { api, makeRequest, validationDetailOrStatus } from './client';
import type { Schemas } from './schemaTypes';
import { asJobId, asPrinterId } from './ids';

export type Forecast = Schemas['FleetForecastOut'];
export type ForecastLane = Schemas['ForecastLaneOut'];
export type ForecastItem = Schemas['ForecastItemOut'];

const request = makeRequest(validationDetailOrStatus);

export const getForecast = () => request<Forecast>(api.GET('/api/v1/fleet/forecast'));

/** Plan a waiting job for one printer (null clears it). A refusal throws with the server's reason. */
export const setPlannedPrinter = (jobId: number, printerId: number | null) =>
  request<unknown>(api.PUT('/api/v1/jobs/{job_id}/planned-printer', {
    params: { path: { job_id: asJobId(jobId) } },
    body: { printer_id: printerId === null ? null : asPrinterId(printerId) },
  }));
