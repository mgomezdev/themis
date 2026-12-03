// Model -> slicer machine profile mapping (BIZ-294): the machine profile is set once per printer model (per slicing provider and
// nozzle variant), not per printer. Suggestions come from the slicing provider when it can offer them; manual entry never needs it.
import { api, makeRequest, type ErrorInfo } from './client';
import type { NozzleVariant } from './printers';
import type { Refine, Schemas } from './schemaTypes';

export type ModelSlicerProfile = Refine<Schemas['SlicerMappingOut'], { flow: 'standard' | 'high_flow' }>;

export type ProfileCandidate = Refine<Schemas['MachineCandidateOut'], { flow: 'standard' | 'high_flow' }>;

export type ProfileVariantOption = Refine<Schemas['NozzleVariantOut'], { flow: 'standard' | 'high_flow' }>;

/** `available` false: the provider can't suggest right now (manual entry still works); `error` says why. */
export type ProfileSuggestions = Refine<Schemas['SlicerSuggestionsOut'], {
  candidates: ProfileCandidate[];
  variants: ProfileVariantOption[];
}>;

const request = makeRequest((e: ErrorInfo) => {
  let detail = e.statusText;                       // a body that isn't JSON keeps the status text
  if (e.json !== undefined) {
    const body = e.json as { detail?: unknown } | null | undefined;
    detail = typeof body?.detail === 'string' ? body.detail : JSON.stringify(body?.detail ?? body);
  }
  return new Error(detail || `${e.status}`);
});

export const variantOf = (m: Pick<ModelSlicerProfile, 'nozzle_diameter_mm' | 'flow'>): NozzleVariant =>
  ({ diameter_mm: m.nozzle_diameter_mm, flow: m.flow });

export async function fetchModelSlicerProfiles(modelUuid: string): Promise<ModelSlicerProfile[]> {
  const rows = await request<ModelSlicerProfile[]>(api.GET('/api/v1/printer-models/{model_uuid}/slicer-profiles', { params: { path: { model_uuid: modelUuid } } }));
  return Array.isArray(rows) ? rows : [];     // a malformed body must never crash the pickers that render this
}

export function createModelSlicerProfile(modelUuid: string, body: {
  provider_plugin_id: string; nozzle_diameter_mm: number; flow?: 'standard' | 'high_flow'; machine_profile: string; is_default?: boolean;
}): Promise<ModelSlicerProfile> {
  return request(api.POST('/api/v1/printer-models/{model_uuid}/slicer-profiles', { params: { path: { model_uuid: modelUuid } }, body }));
}

export function updateModelSlicerProfile(modelUuid: string, id: number, body: { machine_profile?: string; is_default?: boolean }): Promise<ModelSlicerProfile> {
  return request(api.PATCH('/api/v1/printer-models/{model_uuid}/slicer-profiles/{mapping_id}', { params: { path: { model_uuid: modelUuid, mapping_id: id } }, body }));
}

export function deleteModelSlicerProfile(modelUuid: string, id: number): Promise<void> {
  return request(api.DELETE('/api/v1/printer-models/{model_uuid}/slicer-profiles/{mapping_id}', { params: { path: { model_uuid: modelUuid, mapping_id: id } } }));
}

export async function fetchProfileSuggestions(modelUuid: string, providerPluginId?: string): Promise<ProfileSuggestions> {
  const s = await request<Partial<ProfileSuggestions>>(api.GET('/api/v1/printer-models/{model_uuid}/slicer-profiles/suggestions', {
    params: { path: { model_uuid: modelUuid }, query: providerPluginId ? { provider_plugin_id: providerPluginId } : {} },
  }));
  return { provider_plugin_id: s?.provider_plugin_id ?? providerPluginId ?? null, available: !!s?.available, error: s?.error ?? null,
           candidates: Array.isArray(s?.candidates) ? s.candidates : [], variants: Array.isArray(s?.variants) ? s.variants : [] };
}
