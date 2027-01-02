import { useEffect, useMemo, useRef } from 'react';
import { useResource, type LoadStatus } from './resource';
import type { LoadedFilament } from './printers';
import type { Printer } from '../data/types';
import { api, makeRequest, openLiveSocket } from './client';
import { parseWsMessage } from './wsMessages';
import type { Refine, Schemas } from './schemaTypes';
import { UNKNOWN_COLOR } from '../data/helpers';

// `loaded_filaments` and `temperatures` are free-form in the OpenAPI schema, so they are narrowed here.
export type FleetPrinter = Refine<Schemas['FleetPrinterOut'], {
  loaded_filaments: LoadedFilament[];
  temperatures?: {
    nozzle?: number; bed?: number; chamber?: number;
    nozzle_target?: number; bed_target?: number; chamber_target?: number;
    extruders?: { index: number; temp: number; target: number }[];
  } | null;
}>;

// A printer's badge and accent are derived from its type key, never looked up per vendor: shared UI names no plugin
// (pluginIdGuard.test.ts), and a type added by a new plugin gets a stable colour and badge with no change here.
const ACCENTS = ['#22d3ee', '#3b82f6', '#a78bfa', '#34d399', '#fb923c', '#f472b6', '#facc15', '#94a3b8'];

/** Stable per-type accent: the same type key always maps to the same palette entry. */
export function typeAccent(printerType: string): string {
  let h = 0;
  for (const ch of printerType) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  return ACCENTS[h % ACCENTS.length]!;
}

/** Short badge for a type key: initials of a multi-word key (`acme_core_one` → ACO), else its first three letters. */
export function typeBadge(printerType: string): string {
  const words = printerType.split(/[_\s-]+/).filter(Boolean);
  return (words.length > 1 ? words.map(w => w[0]).join('').slice(0, 4) : printerType.slice(0, 3)).toUpperCase();
}

const DORMANT_TEXT: Record<string, string> = {
  plugin_disabled: 'Its plugin is disabled',
  plugin_removed: 'Its plugin is not installed',
};

function mapStatus(p: FleetPrinter): Printer['status'] {
  if (!p.connected) return 'offline';
  // awaiting_plate_clear is surfaced as its own field/cue, not a status — it can be
  // true while actively printing (set on print start), so it must not mask the state.
  switch (p.state) {
    case 'RUNNING': return 'printing';
    case 'PAUSE': return 'paused';
    case 'FAILED': return 'error';
    default: return 'idle';
  }
}

export function toFleetPrinter(p: FleetPrinter): Printer {
  const mat = p.loaded_filaments[0];
  return {
    id: String(p.id),
    name: p.name,
    nickname: p.name,
    model: p.printer_type,
    pluginId: p.plugin_id ?? undefined,
    dormantReason: p.dormant ? (DORMANT_TEXT[p.dormant_reason ?? ''] ?? 'Plugin unavailable') : undefined,
    badge: typeBadge(p.printer_type),
    buildVolume: '',
    canSkipObjects: !!(p.capabilities as Record<string, unknown> | null | undefined)?.skip_objects,
    capabilities: Object.entries(p.capabilities ?? {})
      .filter(([, v]) => v)
      .map(([k]) => k.replace(/_/g, ' ')),
    chamber: false,
    status: mapStatus(p),
    progress: Math.round(p.progress ?? 0),
    timeRemaining: p.remaining_time ?? 0,
    timeElapsed: 0,
    layer:
      p.layer_num != null && p.total_layers != null
        ? { now: p.layer_num, total: p.total_layers }
        : null,
    nozzleTemp: p.temperatures?.nozzle ?? 0,
    nozzleTempTarget: p.temperatures?.nozzle_target ?? 0,
    nozzles: p.temperatures?.extruders,
    bedTemp: p.temperatures?.bed ?? 0,
    chamberTemp: p.temperatures?.chamber ?? null,
    material: mat
      ? { name: mat.name || '—', type: mat.type || '—', color: mat.color || UNKNOWN_COLOR }
      : { name: '—', type: '—', color: UNKNOWN_COLOR },
    materials: p.loaded_filaments.map(m => ({
      name: m.name || '—', type: m.type || '—', color: m.color || UNKNOWN_COLOR,
    })),
    currentJobId: p.current_print ?? null,
    accent: typeAccent(p.printer_type),
    fanModel: p.fan_model ?? 0,
    fanAux: p.fan_aux ?? 0,
    fanBox: p.fan_box ?? 0,
    bedTempTarget: p.temperatures?.bed_target ?? 0,
    queueOn: p.queue_on ?? true,
    queuePausedReason: p.queue_paused_reason ?? null,
    holds: p.holds ?? [],
    holdKind: p.hold_kind ?? null,
    scheduleId: p.schedule_id ?? null,
    schedulePaused: p.schedule_paused ?? false,
    configured: p.configured ?? true,
    configError: p.config_error ?? null,
    awaitingPlateClear: p.awaiting_plate_clear ?? false,
    statusReason: p.status_reason ?? null,
    confirmedIdle: !!p.connected && p.idle === true,
    noSnapshotsWhileIdle: p.no_snapshots_while_idle ?? false,
    alarmCount: p.alarm_count ?? 0,
    alarmSeverity: p.alarm_severity ?? null,
    waivedParts: p.waived_parts ?? 0,
    waiverFlag: p.waiver_flag ?? false,
    waiverStopped: p.waiver_stopped ?? false,
  };
}

async function fetchFleetPrinters(): Promise<FleetPrinter[]> {
  return makeRequest(e => new Error(`${e.status}`))<FleetPrinter[]>(api.GET('/api/v1/fleet'));
}

/** Live fleet in the API's own shape (raw temperatures + capability flags), kept fresh over the WebSocket. */
/** How the fleet load went: the third element of `useFleetRaw`/`useFleetData`, for screens that show loading/error. */
export interface FleetLoad { status: LoadStatus; error: string | null }

export function useFleetRaw(): [FleetPrinter[], () => void, FleetLoad] {
  const { data: raw, setData: setRaw, refetch, status, error } = useResource<FleetPrinter[]>(fetchFleetPrinters, []);
  const knownIds = useRef(new Set<number>());
  knownIds.current = new Set(raw.map(p => p.id));

  useEffect(() => {
    const requested = new Set<number>();   // unknown ids already refetched, so a chatty new printer can't storm /fleet
    // After a reconnect, refetch: printer states pushed while the socket was down are gone.
    return openLiveSocket((e) => {
      try {
        const msg = parseWsMessage(e);
        if (!msg) return;
        if (msg.type === 'printer_topology') {
          refetch();
          return;
        }
        if (msg.type === 'printer_configured' && typeof msg.data.printer_id === 'number') {
          // a connection test finished or the first live connection confirmed the setup (BIZ-369)
          const d = msg.data;
          setRaw(prev => prev.map(p => (p.id === d.printer_id ? { ...p, configured: d.configured, config_error: d.config_error } : p)));
          return;
        }
        if (msg.type === 'printer_state' && typeof msg.data.id === 'number') {
          // A live frame is only vendor telemetry (no name, loaded_filaments, enabled…), so an unknown
          // printer can't be built from it: fetch the full row once instead of rendering the fragment.
          const live = msg.data;
          if (!knownIds.current.has(live.id)) {
            if (!requested.has(live.id)) {
              requested.add(live.id);
              refetch();
            }
            return;
          }
          setRaw(prev => prev.map(p => (p.id === live.id ? { ...p, ...(live as Partial<FleetPrinter>) } : p)));
        }
      } catch {
        // ignore malformed frames
      }
    }, refetch);
  }, [refetch, setRaw]);

  return [raw, refetch, { status, error }];
}

export function useFleetData(): [Printer[], () => void, FleetLoad] {
  const [raw, refetch, load] = useFleetRaw();
  const printers = useMemo(() => raw.map(toFleetPrinter), [raw]);
  return [printers, refetch, load];
}
