import { useEffect, useState } from 'react';
import { apiFetch } from './client';
import { sharedPoll } from './sharedPoll';
import type { Refine, Schemas } from './schemaTypes';

export interface OrcaMachine {
  uuid: string;
  name: string;
  manufacturer: string | null;
  model: string | null;
  nozzle: string | null;
  extruder_count: number;
  bed_size_x: number | null;
  bed_size_y: number | null;
}

export interface OrcaProcess {
  uuid: string;
  name: string;
  compatible_printers: string[];
  layer_height: number | null;
}

export interface OrcaFilament {
  uuid: string;
  name: string;
  display_name: string;
  filament_type: string;
  filament_colour: string;
  filament_vendor: string;
  compatible_printers: string[];
}

export interface OrcaCatalog {
  machine: OrcaMachine[];
  process: OrcaProcess[];
  filament: OrcaFilament[];
}

export const getOrcaCatalog = (): Promise<OrcaCatalog> =>
  apiFetch('/api/v1/laminus/catalog').then(r => {
    if (!r.ok) throw new Error(`${r.status}`);
    return r.json();
  });

// The sidecar's health fields are free-form JSON in the OpenAPI schema, so they are narrowed here.
export type OrcaCatalogStatus = Refine<Schemas['CatalogStatusOut'], {
  laminus: { catalog_loaded: boolean; catalog_building: boolean; profile_count: number | null } | null;
}>;

export const getOrcaCatalogStatus = (): Promise<OrcaCatalogStatus> =>
  apiFetch('/api/v1/laminus/catalog/status').then(r => {
    if (!r.ok) throw new Error(`${r.status}`);
    return r.json();
  });

/** Laminus's status, polled once for the status strip, the sidebar chip and the queue's banner together. */
export const { usePoll: useLaminusStatus } = sharedPoll(getOrcaCatalogStatus, 30_000);

export function useOrcaCatalog() {
  const [catalog, setCatalog] = useState<OrcaCatalog | null>(null);
  const [loading, setLoading] = useState(true);
  useEffect(() => {
    let alive = true;
    getOrcaCatalog()
      .then(d => { if (alive) { setCatalog(d); setLoading(false); } })
      .catch(() => { if (alive) setLoading(false); });
    return () => { alive = false; };
  }, []);
  return { catalog, loading };
}
