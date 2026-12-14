// frontend/src/api/maintenance.ts
import { useCallback, useEffect, useState } from 'react';
import { fetchPrinters, fetchMachineCatalog, type ApiPrinter, type MachinePreset } from './printers';
import { api, makeRequest, statusAndText } from './client';
import type { Refine, Schemas } from './schemaTypes';
import type { PrinterId } from './ids';

export type TriggerType = Schemas['TriggerOut']['trigger_type'];
export type CalendarUnit = NonNullable<Schemas['TriggerOut']['unit']>;

// `id` is absent on a trigger the client is still composing (the same shape is sent back when replacing a trigger set).
export type MaintenanceTrigger = Refine<Schemas['TriggerOut'], { id?: number }>;

export type MaintenanceItem = Refine<Schemas['MaintenanceItemOut'], { triggers: MaintenanceTrigger[] }>;

export type MaintenanceTemplate = Refine<Schemas['MaintenanceTemplateOut'], { triggers: MaintenanceTrigger[] }>;

export type MaintenanceStatusRow = Schemas['DueStatusOut'];

export type MaintenanceHistoryRow = Schemas['MaintenanceHistoryOut'];

export interface FleetVendorModel {
  vendor: string;
  printer_model: string;
}

export function resolveVendorModelForProfile(
  profile: string | null,
  catalog: Pick<MachinePreset, 'name' | 'vendor' | 'printer_model'>[],
): FleetVendorModel | null {
  if (!profile) return null;
  const match = catalog.find(c => c.name === profile);
  return match ? { vendor: match.vendor, printer_model: match.printer_model } : null;
}

export function resolveFleetVendorModels(
  printers: Pick<ApiPrinter, 'machine_profile'>[],
  catalog: Pick<MachinePreset, 'name' | 'vendor' | 'printer_model'>[],
): FleetVendorModel[] {
  const seen = new Set<string>();
  const result: FleetVendorModel[] = [];
  for (const p of printers) {
    const resolved = resolveVendorModelForProfile(p.machine_profile, catalog);
    if (!resolved) continue;
    const key = `${resolved.vendor} ${resolved.printer_model}`;
    if (seen.has(key)) continue;
    seen.add(key);
    result.push(resolved);
  }
  return result.sort((a, b) =>
    a.vendor.localeCompare(b.vendor) || a.printer_model.localeCompare(b.printer_model));
}

export function useFleetVendorModels(): FleetVendorModel[] {
  const [models, setModels] = useState<FleetVendorModel[]>([]);
  useEffect(() => {
    let alive = true;
    Promise.all([fetchPrinters(), fetchMachineCatalog()])
      .then(([printers, catalog]) => { if (alive) setModels(resolveFleetVendorModels(printers, catalog)); })
      .catch(console.error);
    return () => { alive = false; };
  }, []);
  return models;
}

const request = makeRequest(statusAndText);

export const getMaintenanceItems = () => request<MaintenanceItem[]>(api.GET('/api/v1/maintenance/items'));

export const createMaintenanceItem = (b: {
  name: string; scope: 'general' | 'model'; machine_vendor?: string | null;
  machine_model?: string | null; notes?: string | null; can_hold?: boolean; triggers: MaintenanceTrigger[];
}) => request<MaintenanceItem>(api.POST('/api/v1/maintenance/items', { body: b }));

export const updateMaintenanceItem = (id: number, b: Partial<Pick<MaintenanceItem,
  'name' | 'scope' | 'machine_vendor' | 'machine_model' | 'enabled' | 'notes' | 'can_hold'>>) =>
  request<MaintenanceItem>(api.PATCH('/api/v1/maintenance/items/{item_id}', { params: { path: { item_id: id } }, body: b }));

export const setMaintenanceTriggers = (id: number, triggers: MaintenanceTrigger[]) =>
  request<MaintenanceItem>(api.PUT('/api/v1/maintenance/items/{item_id}/triggers', { params: { path: { item_id: id } }, body: { triggers } }));

export const deleteMaintenanceItem = (id: number) =>
  request<Schemas['DeletedOut']>(api.DELETE('/api/v1/maintenance/items/{item_id}', { params: { path: { item_id: id } } }));

export const getMaintenanceTemplates = () => request<MaintenanceTemplate[]>(api.GET('/api/v1/maintenance/templates'));

export const getMaintenanceStatus = () => request<MaintenanceStatusRow[]>(api.GET('/api/v1/maintenance/status'));

export const completeMaintenanceItem = (printerId: PrinterId, itemId: number, note?: string) =>
  request<Schemas['MaintenanceDoneOut']>(api.POST('/api/v1/maintenance/printers/{printer_id}/items/{item_id}/complete', {
    params: { path: { printer_id: printerId, item_id: itemId } }, body: note ? { note } : undefined }));

// BIZ-413: lift an overdue item's hold on the printer for `hours`; it comes back if the item is still not done.
export const snoozeMaintenanceItem = (printerId: PrinterId, itemId: number, hours: number) =>
  request<Schemas['MaintenanceSnoozeOut']>(api.POST('/api/v1/maintenance/printers/{printer_id}/items/{item_id}/snooze', {
    params: { path: { printer_id: printerId, item_id: itemId } }, body: { hours } }));

export const getMaintenanceHistory = (printerId: PrinterId) =>
  request<MaintenanceHistoryRow[]>(api.GET('/api/v1/maintenance/printers/{printer_id}/history', { params: { path: { printer_id: printerId } } }));

export function useMaintenanceItems(): { items: MaintenanceItem[]; refetch: () => void } {
  const [items, setItems] = useState<MaintenanceItem[]>([]);
  const [tick, setTick] = useState(0);
  const refetch = useCallback(() => setTick(t => t + 1), []);
  useEffect(() => {
    let alive = true;
    getMaintenanceItems().then(d => { if (alive) setItems(d); }).catch(console.error);
    return () => { alive = false; };
  }, [tick]);
  return { items, refetch };
}

export function useMaintenanceStatus(): { rows: MaintenanceStatusRow[]; refetch: () => void } {
  const [rows, setRows] = useState<MaintenanceStatusRow[]>([]);
  const [tick, setTick] = useState(0);
  const refetch = useCallback(() => setTick(t => t + 1), []);
  useEffect(() => {
    let alive = true;
    getMaintenanceStatus().then(d => { if (alive) setRows(d); }).catch(console.error);
    return () => { alive = false; };
  }, [tick]);
  return { rows, refetch };
}
