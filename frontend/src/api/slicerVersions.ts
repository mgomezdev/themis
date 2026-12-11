// BIZ-416: slicer engine versions — each slicing provider's default and installed releases, and printers pinned to one.
import { api, makeRequest, statusAndText } from './client';
import type { Schemas } from './schemaTypes';

const request = makeRequest(statusAndText);

export type SlicerVersions = Schemas['SlicerVersionsOut'];
export type PinnedPrinter = Schemas['PinnedPrinterOut'];

export function getSlicerVersions(): Promise<SlicerVersions> {
  return request(api.GET('/api/v1/slicer/versions'));
}

/** Every installed release any provider offers, newest first as the providers list them, without repeats. */
export function installedVersions(v: SlicerVersions): string[] {
  return [...new Set(v.providers.flatMap(p => p.versions))];
}
