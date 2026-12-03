import { useCallback, useEffect, useState } from 'react';
import { api, makeRequest, openLiveSocket, statusAndText, parseFrame } from './client';
import type { Refine, Schemas } from './schemaTypes';

export type Severity = Schemas['AlarmSettingsOut']['min_severity'];
export const SEVERITIES: Severity[] = ['info', 'warning', 'error', 'fatal'];

// An alarm's own `severity` / `worst` stay plain strings in the schema: a printer plugin reports them and nothing validates them
// (`services/alarms.rank` maps an unknown one to the lowest), so only the settings route, which does, is typed with the union.
export type PrinterAlarm = Refine<Schemas['AlarmOut'], { severity: Severity }>;

export type AlarmSummary = Refine<Schemas['AlarmSummaryOut'], {
  worst: Severity | null;
  printers: Array<Refine<Schemas['AlarmPrinterSummaryOut'], { worst: Severity }>>;
}>;

export type AlarmStatus = 'active' | 'unacknowledged' | 'all';

const request = makeRequest(statusAndText);

export async function listAlarms(status: AlarmStatus = 'active', printerId?: number): Promise<PrinterAlarm[]> {
  const body = await request<PrinterAlarm[]>(api.GET('/api/v1/alarms', {
    params: { query: { status, ...(printerId != null ? { printer_id: printerId } : {}) } },
  }));
  return Array.isArray(body) ? body : [];
}

export function acknowledgeAlarm(id: number): Promise<PrinterAlarm> {
  return request(api.POST('/api/v1/alarms/{alarm_id}/acknowledge', { params: { path: { alarm_id: id } } }));
}

export function acknowledgeAll(printerId?: number): Promise<Schemas['AcknowledgedAllOut']> {
  return request(api.POST('/api/v1/alarms/acknowledge-all', { params: { query: printerId != null ? { printer_id: printerId } : {} } }));
}

export function getAlarmSettings(): Promise<Schemas['AlarmSettingsOut']> {
  return request(api.GET('/api/v1/alarms/settings'));
}

export function saveAlarmSettings(minSeverity: Severity): Promise<{ min_severity: Severity }> {
  return request(api.PUT('/api/v1/alarms/settings', { body: { min_severity: minSeverity } }));
}

/** Re-runs `load` on mount, whenever the server says alarms changed (WebSocket `alarms_changed`) and after a reconnect. */
export function useAlarmFeed<T>(load: () => Promise<T>, initial: T): [T, () => void] {
  const [data, setData] = useState<T>(initial);
  const [tick, setTick] = useState(0);
  const refetch = useCallback(() => setTick(t => t + 1), []);

  useEffect(() => {
    let alive = true;
    load().then(d => { if (alive) setData(d); }).catch(console.error);
    return () => { alive = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tick]);

  useEffect(() => openLiveSocket((e) => {
    try {
      if ((parseFrame(e) as { type?: string }).type === 'alarms_changed') refetch();
    } catch { /* ignore malformed frames */ }
  }, refetch), [refetch]);

  return [data, refetch];
}

const EMPTY_SUMMARY: AlarmSummary = { count: 0, worst: null, printers: [] };

export function useAlarmSummary(): AlarmSummary {
  const [summary] = useAlarmFeed<AlarmSummary>(async () => {
    const body = await request<AlarmSummary>(api.GET('/api/v1/alarms/summary'));
    return typeof body?.count === 'number' ? body : EMPTY_SUMMARY;
  }, EMPTY_SUMMARY);
  return summary;
}
