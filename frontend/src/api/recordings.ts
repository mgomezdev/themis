import { api, makeRequest, withKeyParam } from './client';
import type { Schemas } from './schemaTypes';
import type { PrinterId } from './ids';

/** One recording (a timelapse) a printer stored. `id` is the printer plugin's own handle: pass it back verbatim. */
export type PrinterRecording = Schemas['PrinterRecordingOut'];
/** One printer's recordings; `error` = couldn't look, `unavailable` = nothing to serve in its setup (a note, not a failure). */
export type PrinterRecordings = Schemas['PrinterRecordingsEntry'];

const request = makeRequest(e => {
  const detail = (e.json as { detail?: string } | null | undefined)?.detail ?? '';
  return new Error(detail || `${e.status} ${e.statusText}`);
});

export async function listAllRecordings(): Promise<PrinterRecordings[]> {
  const body = await request<{ printers: PrinterRecordings[] }>(api.GET('/api/v1/printers/recordings/all'));
  return Array.isArray(body?.printers) ? body.printers : [];
}

export function deleteRecording(printerId: PrinterId, recordingId: string): Promise<Schemas['OkOut']> {
  return request(api.DELETE('/api/v1/printers/{printer_id}/recordings',
    { params: { path: { printer_id: printerId }, query: { recording_id: recordingId } } }));
}

const q = (recordingId: string) => `recording_id=${encodeURIComponent(recordingId)}`;

/** Streamed through Themis with byte ranges, so a <video> can play and seek it. */
export function recordingVideoUrl(printerId: PrinterId, recordingId: string): string {
  return withKeyParam(`/api/v1/printers/${printerId}/recordings/content?${q(recordingId)}`);
}

export function recordingDownloadUrl(printerId: PrinterId, recordingId: string): string {
  return withKeyParam(`/api/v1/printers/${printerId}/recordings/content?${q(recordingId)}&download=true`);
}

export function recordingThumbnailUrl(printerId: PrinterId, recordingId: string): string {
  return withKeyParam(`/api/v1/printers/${printerId}/recordings/thumbnail?${q(recordingId)}`);
}
