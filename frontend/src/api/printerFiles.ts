import { apiFetch } from './client';
import type { Refine, Schemas } from './schemaTypes';

const BASE = '/api/v1/printers';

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

async function request<T>(url: string, init?: RequestInit): Promise<T> {
  const resp = await apiFetch(url, init);
  if (!resp.ok) {
    let detail = '';
    try { detail = (await resp.json())?.detail ?? ''; } catch { /* not JSON */ }
    throw new Error(detail || `${resp.status} ${resp.statusText}`);
  }
  return resp.json();
}

export async function listAllPrinterFiles(): Promise<MergedPrinterFiles[]> {
  const body = await request<{ printers: MergedPrinterFiles[] }>(`${BASE}/files/all`);
  return Array.isArray(body?.printers) ? body.printers : [];
}

export function listPrinterFiles(printerId: number, directory = '/'): Promise<PrinterFilesListing> {
  return request(`${BASE}/${printerId}/files?directory=${encodeURIComponent(directory)}`);
}

export function printStoredFile(printerId: number, fileId: string): Promise<Schemas['StoredFilePrintOut']> {
  return request(`${BASE}/${printerId}/files/print`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ file_id: fileId }),
  });
}

export function deleteStoredFile(printerId: number, fileId: string): Promise<Schemas['OkOut']> {
  return request(`${BASE}/${printerId}/files?file_id=${encodeURIComponent(fileId)}`, { method: 'DELETE' });
}

export function copyStoredFileToLibrary(printerId: number, fileId: string): Promise<{ id: number; original_filename: string }> {
  return request(`${BASE}/${printerId}/files/to-library`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ file_id: fileId }),
  });
}
