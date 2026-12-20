import { useEffect } from 'react';
import { useResource } from './resource';
import { api, makeRequest, openLiveSocket, statusAndText } from './client';
import { parseWsMessage } from './wsMessages';
import type { Schemas } from './schemaTypes';
import type { PrinterId } from './ids';

export type Severity = Schemas['AlarmSettingsOut']['min_severity'];
export const SEVERITIES: Severity[] = ['info', 'warning', 'error', 'fatal'];

// A printer plugin reports an alarm's severity; the backend maps an unknown one to `info` where the alarm is built, so `severity` /
// `worst` are the same closed union as the settings route's.
export type PrinterAlarm = Schemas['AlarmOut'];

export type AlarmSummary = Schemas['AlarmSummaryOut'];

export type AlarmStatus = 'active' | 'unacknowledged' | 'all';

const request = makeRequest(statusAndText);

export async function listAlarms(status: AlarmStatus = 'active', printerId?: PrinterId): Promise<PrinterAlarm[]> {
  const body = await request<PrinterAlarm[]>(api.GET('/api/v1/alarms', {
    params: { query: { status, ...(printerId != null ? { printer_id: printerId } : {}) } },
  }));
  return Array.isArray(body) ? body : [];
}

export function acknowledgeAlarm(id: number): Promise<PrinterAlarm> {
  return request(api.POST('/api/v1/alarms/{alarm_id}/acknowledge', { params: { path: { alarm_id: id } } }));
}

export function acknowledgeAll(printerId?: PrinterId): Promise<Schemas['AcknowledgedAllOut']> {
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
  const { data, refetch } = useResource<T>(load, initial);

  useEffect(() => openLiveSocket((e) => {
    try {
      if (parseWsMessage(e)?.type === 'alarms_changed') refetch();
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
