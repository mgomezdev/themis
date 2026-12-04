import { api, makeRequest } from './client';
import type { Refine, Schemas } from './schemaTypes';
import type { FileId, PrinterId } from './ids';

export interface PrinterFileMeta {
  estimated_seconds?: number;
  filament_grams?: number;
  filament_mm?: number;
  slicer?: string;
}

/** `id` is passed back to print / delete / to-library / as `directory`. `metadata` is free-form in the schema, so it is narrowed. */
export type PrinterFileEntry = Refine<Schemas['PrinterFileOut'], { metadata: PrinterFileMeta | null }>;

export type PrinterFilesListing = Refine<Schemas['PrinterFileListOut'], { files: PrinterFileEntry[] }>;

export type MergedPrinterFiles = Refine<Schemas['PrinterFilesEntry'], { files: PrinterFileEntry[] }>;

const request = makeRequest(e => {
  const detail = (e.json as { detail?: string } | null | undefined)?.detail ?? '';   // a body that isn't JSON has none
  return new Error(detail || `${e.status} ${e.statusText}`);
});

export async function listAllPrinterFiles(): Promise<MergedPrinterFiles[]> {
  const body = await request<{ printers: MergedPrinterFiles[] }>(api.GET('/api/v1/printers/files/all'));
  return Array.isArray(body?.printers) ? body.printers : [];
}

export function listPrinterFiles(printerId: PrinterId, directory = '/'): Promise<PrinterFilesListing> {
  return request(api.GET('/api/v1/printers/{printer_id}/files', { params: { path: { printer_id: printerId }, query: { directory } } }));
}

export function printStoredFile(printerId: PrinterId, fileId: string): Promise<Schemas['StoredFilePrintOut']> {
  return request(api.POST('/api/v1/printers/{printer_id}/files/print', { params: { path: { printer_id: printerId } }, body: { file_id: fileId } }));
}

export function deleteStoredFile(printerId: PrinterId, fileId: string): Promise<Schemas['OkOut']> {
  return request(api.DELETE('/api/v1/printers/{printer_id}/files', { params: { path: { printer_id: printerId }, query: { file_id: fileId } } }));
}

export function copyStoredFileToLibrary(printerId: PrinterId, fileId: string): Promise<{ id: FileId; original_filename: string }> {
  return request(api.POST('/api/v1/printers/{printer_id}/files/to-library', { params: { path: { printer_id: printerId } }, body: { file_id: fileId } }));
}
