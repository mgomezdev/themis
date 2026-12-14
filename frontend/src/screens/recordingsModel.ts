import type { PrinterRecording, PrinterRecordings } from '../api/recordings';
import type { PrinterId } from '../api/ids';

/** One recording with the printer it lives on: the gallery is flat across printers, newest first. */
export interface RecordingItem {
  key: string;
  printerId: PrinterId;
  printerName: string;
  canDelete: boolean;
  rec: PrinterRecording;
}

export type Grouping = 'none' | 'day' | 'printer';
export const SPEEDS = [0.5, 1, 2, 4] as const;

export function flatten(printers: PrinterRecordings[]): RecordingItem[] {
  return printers
    .flatMap(p => p.recordings.map(rec => ({
      key: `${p.printer_id}:${rec.id}`, printerId: p.printer_id, printerName: p.printer_name, canDelete: p.can_delete, rec,
    })))
    .sort((a, b) => (b.rec.created_at ?? '').localeCompare(a.rec.created_at ?? ''));
}

/** "Today" / "Yesterday" / "Fri, Dec 11" (with the year when it isn't this one); undated recordings last. */
export function dayLabel(iso: string | null, now = new Date()): string {
  if (!iso) return 'Undated';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return 'Undated';
  const day = (x: Date) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const diff = Math.round((day(now) - day(d)) / 86_400_000);
  if (diff === 0) return 'Today';
  if (diff === 1) return 'Yesterday';
  return d.toLocaleDateString(undefined, {
    weekday: 'short', month: 'short', day: 'numeric', ...(d.getFullYear() !== now.getFullYear() ? { year: 'numeric' } : {}),
  });
}

/** Sections of the (already newest-first) list: one untitled section, one per day, or one per printer. */
export function groupItems(items: RecordingItem[], grouping: Grouping): { label: string; items: { item: RecordingItem; index: number }[] }[] {
  if (grouping === 'none') return items.length ? [{ label: '', items: items.map((item, index) => ({ item, index })) }] : [];
  const out = new Map<string, { item: RecordingItem; index: number }[]>();
  items.forEach((item, index) => {
    const label = grouping === 'day' ? dayLabel(item.rec.created_at) : item.printerName;
    out.set(label, [...(out.get(label) ?? []), { item, index }]);
  });
  return [...out].map(([label, entries]) => ({ label, items: entries }));
}

