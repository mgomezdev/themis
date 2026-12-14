import { useCallback, useEffect, useState } from 'react';
import type { LibraryFile, FolderNode } from '../data/types';
import { api, errorInfo, makeRequest, statusAndText, uploadForm, urlSearchQuery } from './client';
import type { Refine, Schemas } from './schemaTypes';
import type { FileId, TagId } from './ids';

const request = makeRequest(statusAndText);

export type FileKindFilter = 'all' | 'models' | 'sliced';
export interface FileFilter { folder?: string; tags?: string[]; search?: string; sort?: string; kind?: FileKindFilter; }

export function getFiles(filter: FileFilter = {}): Promise<LibraryFile[]> {
  const query = {
    ...(filter.folder ? { folder: filter.folder } : {}),
    ...(filter.search ? { search: filter.search } : {}),
    ...(filter.sort ? { sort: filter.sort } : {}),
    ...(filter.kind && filter.kind !== 'all' ? { kind: filter.kind } : {}),
    ...(filter.tags?.length ? { tags: filter.tags } : {}),
  };
  return request<LibraryFile[]>(api.GET('/api/v1/files', { params: { query }, querySerializer: urlSearchQuery }));
}

export const getFolderTree = () => request<FolderNode>(api.GET('/api/v1/files/tree'));

/** Real on-disk folder hierarchy incl. empty folders (for the move picker). */
export const getFolderDirs = () => request<FolderNode>(api.GET('/api/v1/files/dirs'));

export type FileEligibility = Schemas['FileEligibilityOut'];

export const getFileEligibility = (id: FileId) => request<FileEligibility>(api.GET('/api/v1/files/{file_id}/eligibility', { params: { path: { file_id: id } } }));

/** Replace the printer models a pre-sliced file may be sent to (registry UUIDs). */
export const setFileEligibility = (id: FileId, modelUuids: string[]) =>
  request<FileEligibility>(api.PUT('/api/v1/files/{file_id}/eligibility', { params: { path: { file_id: id } }, body: { model_uuids: modelUuids } }));

export type FileLinks = Schemas['FileLinksOut'];
export type FileLinkSuggestion = Schemas['FileLinkSuggestionOut'];

/** BIZ-392: the models a pre-sliced file prints, or the pre-sliced files that print a model, with completed-job counts. */
export const getFileLinks = (id: FileId) =>
  request<FileLinks>(api.GET('/api/v1/files/{file_id}/links', { params: { path: { file_id: id } } }));
/** One link target: a model file, and for a 3MF the plate or object of it that the pre-sliced file prints. */
export type FileLinkTarget = { model_file_id: number; target_kind?: 'file' | '3mf_plate' | '3mf_object'; target_ref?: string | null };
/** Replace the models (and 3MF parts) a pre-sliced file prints. */
export const setFileLinks = (id: FileId, targets: FileLinkTarget[]) =>
  request<FileLinks>(api.PUT('/api/v1/files/{file_id}/links', { params: { path: { file_id: id } }, body: { links: targets } }));
export const getFileLinkSuggestions = (id: FileId) =>
  request<FileLinkSuggestion[]>(api.GET('/api/v1/files/{file_id}/link-suggestions', { params: { path: { file_id: id } } }));

export async function uploadLibraryFile(file: File, folder?: string, eligibleModelUuids: string[] = []): Promise<LibraryFile> {
  const body = new FormData();
  body.append('file', file);
  if (folder) body.append('folder', folder);
  for (const u of eligibleModelUuids) body.append('eligible_model_uuids', u);
  return uploadForm<LibraryFile>('/api/v1/files/upload', body, statusAndText);
}

export const createFolder = (path: string) =>
  request<Schemas['FolderPathOut']>(api.POST('/api/v1/files/folders', { body: { path } }));
export const deleteFolder = (path: string) =>
  request<Schemas['FolderDeletedOut']>(api.DELETE('/api/v1/files/folders', { params: { query: { path } } }));
export const updateFile = (id: FileId, b: { name?: string; folder?: string }) =>
  request<LibraryFile>(api.PATCH('/api/v1/files/{file_id}', { params: { path: { file_id: id } }, body: b }));
export type CachedVersionRef = { id: number; file_id: FileId; name: string; folder: string };
export type DeleteFileResult =
  | Schemas['FileDeletedOut']
  | { needsChoice: true; versions: CachedVersionRef[] };

/** Delete a library file. A model with cached sliced versions answers 409 with them until `versions` says what to do
 * with them (`delete` together, or `keep` as standalone gcode) — returned as `needsChoice` rather than thrown. */
export async function deleteFile(id: FileId, versions?: 'delete' | 'keep'): Promise<DeleteFileResult> {
  const { data, response } = await api.DELETE('/api/v1/files/{file_id}', {
    params: { path: { file_id: id }, query: versions ? { versions } : {} },
  });
  if (response.status === 409) {
    const body = (errorInfo(response).json as { detail?: { versions?: CachedVersionRef[] } } | null | undefined) ?? null;
    if (body?.detail && typeof body.detail === 'object' && Array.isArray(body.detail.versions)) {
      return { needsChoice: true, versions: body.detail.versions };
    }
  }
  if (!response.ok) throw statusAndText(errorInfo(response));
  return data as DeleteFileResult;
}
export const addFileTag = (id: FileId, tagId: TagId) =>
  request<unknown>(api.POST('/api/v1/files/{file_id}/tags', { params: { path: { file_id: id } }, body: { tag_id: tagId } }));
export const removeFileTag = (id: FileId, tagId: TagId) =>
  request<unknown>(api.DELETE('/api/v1/files/{file_id}/tags/{tag_id}', { params: { path: { file_id: id, tag_id: tagId } } }));
export const rescanLibrary = () =>
  request<Schemas['app__api__schemas__files__RescanOut']>(api.POST('/api/v1/files/rescan'));
/** A cached sliced version of a model (BIZ-193): what it was sliced with, and whether it's still a good match. */
// `filament_presets`, `bed_type`, `overrides` and `stale_reasons` are looser in the OpenAPI schema, so they are narrowed here.
// `stale`: presets or OrcaSlicer changed since (null = couldn't tell, sidecar unreachable). `printable_now`: an enabled printer of
// that make/model can print it now. `model_uuids`: printer models whose slicer profile this was sliced for (BIZ-294).
export type SlicedVersion = Refine<Schemas['SlicedVersionOut'], {
  filament_presets: string[];
  bed_type: string | null;
  overrides: Record<string, string>;
}>;

export const getSlicedVersions = (fileId: FileId, plate?: number) =>
  request<SlicedVersion[]>(api.GET('/api/v1/files/{file_id}/sliced-versions', { params: { path: { file_id: fileId }, query: plate != null ? { plate } : {} } }));

export const fileThumbnailUrl = (f: LibraryFile) => f.thumbnail_url ?? undefined;

export function useFiles(filter: FileFilter): { files: LibraryFile[]; refetch: () => void } {
  const [files, setFiles] = useState<LibraryFile[]>([]);
  const [tick, setTick] = useState(0);
  const refetch = useCallback(() => setTick(t => t + 1), []);
  const key = JSON.stringify(filter);
  useEffect(() => {
    let alive = true;
    getFiles(JSON.parse(key) as FileFilter).then(d => { if (alive) setFiles(d); }).catch(console.error);
    return () => { alive = false; };
  }, [key, tick]);
  return { files, refetch };
}

/** One object of a 3MF (BIZ-356), for picking a project item. */
export type ModelObject = Schemas['ModelObjectOut'];

export const getModelObjects = (id: FileId) => request<ModelObject[]>(api.GET('/api/v1/files/{file_id}/objects', { params: { path: { file_id: id } } }));
