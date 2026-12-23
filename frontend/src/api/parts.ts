// The part library (/api/v1/parts): parts that are printed, purchased or assembled, whether or not a file exists.
import { api, makeRequest, validationDetailOrStatus } from './client';
import { useResource } from './resource';
import type { Schemas } from './schemaTypes';
import type { FileId, PartId } from './ids';

const request = makeRequest(validationDetailOrStatus);   // the server's refusals name the parts involved: shown as they are

export type Part = Schemas['PartOut'];
export type PartKind = Part['kind'];
export type PartFile = Schemas['PartFileOut'];
export type PartRef = Schemas['PartRefOut'];
/** What choosing a part brings into a project: itself, or everything in an assembly with totals. */
export type PartContents = Schemas['PartContentsOut'];
export type PartLine = Schemas['PartLineOut'];

export interface PartFields {
  name: string;
  kind: PartKind;
  part_number: string | null;
  supplier: string | null;
  url: string | null;
  unit_cost: number | null;
  notes: string | null;
}
export type PartFileTarget = { file_id: FileId; target_kind: 'file' | '3mf_plate' | '3mf_object'; target_ref: string | null };

const at = (id: PartId) => ({ params: { path: { part_id: id } } });

export const listParts = () => request<Part[]>(api.GET('/api/v1/parts'));
export const getPart = (id: PartId) => request<Part>(api.GET('/api/v1/parts/{part_id}', at(id)));
export const createPart = (body: { name: string; kind: PartKind }) => request<Part>(api.POST('/api/v1/parts', { body }));
export const updatePart = (id: PartId, body: Partial<PartFields> & { default_file_id?: FileId | null }) =>
  request<Part>(api.PATCH('/api/v1/parts/{part_id}', { ...at(id), body }));
export const deletePart = (id: PartId) => request<{ deleted: number }>(api.DELETE('/api/v1/parts/{part_id}', at(id)));
/** Replace the files (or the plates / objects of them) that make a part. */
export const setPartFiles = (id: PartId, files: PartFileTarget[]) =>
  request<Part>(api.PUT('/api/v1/parts/{part_id}/files', { ...at(id), body: { files } }));
/** Replace what an assembly is made of. */
export const setPartComponents = (id: PartId, components: { part_id: PartId; quantity: number }[]) =>
  request<Part>(api.PUT('/api/v1/parts/{part_id}/components', { ...at(id), body: { components } }));
export const getPartContents = (id: PartId) => request<PartContents>(api.GET('/api/v1/parts/{part_id}/contents', at(id)));

export function useParts() {
  const { data: parts, refetch, status, error } = useResource<Part[]>(listParts, []);
  return { parts, refetch, status, error };
}
