import { useEffect, useState } from 'react';
import { fetchSlotConflicts } from '../api/printers';
import { slotBinding, type LoadedFilament } from '../api/printers';
import type { PrinterId } from '../api/ids';

type Slots = readonly LoadedFilament[] | null | undefined;

/** What decides a slot's conflict: the tuple and the bound spool. */
const slotKey = (s: LoadedFilament | undefined): string =>
  s ? JSON.stringify([s.manufacturer ?? null, s.type, s.subtype ?? null, s.color, slotBinding(s), !!s.reported]) : '';

export interface SlotReport {
  conflicts: number[];
  /** Themis can set this printer's slots to the spools bound to them. */
  writable: boolean;
}
const NOTHING: SlotReport = { conflicts: [], writable: false };

/** The slot indexes of a printer whose bound spool differs from what the printer reports (none while unknown or unreachable).
 *  `stored` = the slots as the server has them: they are re-read whenever those change (a save, a telemetry refresh). `edited` = the
 *  slots as the form holds them: a slot edited since (tuple or spool) is left out, since the server's verdict was about the stored one. */
export function useSlotReport(printerId: PrinterId, stored?: Slots, edited?: Slots, enabled = true): SlotReport {
  const [report, setReport] = useState<SlotReport>(NOTHING);
  const storedKey = JSON.stringify((stored ?? []).map(slotKey));
  useEffect(() => {
    if (!enabled || !Number.isFinite(printerId)) { setReport(NOTHING); return; }
    let alive = true;
    fetchSlotConflicts(printerId)
      .then(r => { if (alive) setReport({ conflicts: Array.isArray(r?.conflicts) ? r.conflicts : [], writable: r?.writable === true }); })
      .catch(() => { if (alive) setReport(NOTHING); });
    return () => { alive = false; };
  }, [printerId, storedKey, enabled]);
  if (!edited || !stored) return report;
  return { ...report, conflicts: report.conflicts.filter(i => slotKey(edited[i]) === slotKey(stored[i])) };
}

export const useSlotConflicts = (...args: Parameters<typeof useSlotReport>): number[] => useSlotReport(...args).conflicts;
