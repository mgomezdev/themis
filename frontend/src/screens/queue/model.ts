// Queue: the display shape of a job and how a block / failure reason is worded.
import { type ApiJob } from '../../api/queue';
import type { FileId, JobId, PrinterId, ProjectId } from '../../api/ids';

// ---- DisplayJob: flattened shape for rendering ----
export interface DisplayJob {
  id: string;
  rawId: JobId;
  fileName: string | null;
  projectId: ProjectId | null;
  projectName: string | null;
  poolName: string | null;           // BIZ-362: the print pool this plate was packed from
  plateName: string;
  status: string;
  blockReason: string | null;
  waitingReason: string | null;     // BIZ-412: sliced but not starting yet, e.g. "Waiting for power slot"
  notBefore: string | null;
  materials: string[];
  eligiblePrinters: Array<{ id: PrinterId; name: string }>;
  estTime: number;
  filamentG: number;
  elapsed: number;
  progress: number;
  layer: { now: number; total: number } | null;
  sliced: boolean;
  queuePosition: number;
  ordinalRank: number;
  fileId: FileId;
  thumbnailPath: string | null;
  printerName: string | null;
  lowStockWarning: ApiJob['low_stock_warning'];
  createdAt: string;
  /** The assigned printer (string id, as `Printer.id`), for the inline "Ready for new work" button. */
  printerId: string | null;
  /** The print is over on the printer (idle, plate gate set) but the job still reads printing/paused: show
   *  "Clear plate" and the ready button, not a live progress bar (`needsPlateClear`). */
  clearPlate: boolean;
  /** Its printer is paused: why, in the printer's words (or that it gave no reason). Null while not paused. */
  pauseReason: string | null;
  sliceCache: Pick<ApiJob, 'status' | 'save_slice' | 'sliced_version_id' | 'slice_cache_info'>;
}

// ---- Clear-plate state ----
/** Themis sets the plate gate *before* sending a start, so a just-started printer is briefly idle with the gate set.
 *  Only a job that has read printing/paused this long, on an idle gated printer, is treated as finished. */
export const START_GRACE_MS = 90_000;

type PlatePrinter = { id: string; awaitingPlateClear: boolean; confirmedIdle?: boolean };
type PlateJob = Pick<ApiJob, 'status' | 'assigned_printer_id' | 'updated_at'>;

export function needsPlateClear(job: PlateJob, printer: PlatePrinter | undefined, now: number): boolean {
  if (job.status !== 'printing' && job.status !== 'paused') return false;
  if (!printer?.confirmedIdle || !printer.awaitingPlateClear) return false;
  const since = Date.parse(job.updated_at);
  return Number.isFinite(since) && now - since >= START_GRACE_MS;
}

/** Printers whose plate needs clearing that no queue card already covers: idle with the gate set, and no job of
 *  theirs in the list that is starting (claimed / slicing / uploading) or printing. A finished print still marked
 *  printing gets its own "Clear plate" card (`needsPlateClear`), so it isn't repeated here; this strip is for the
 *  common case, a completed job that has already left the queue. */
export function printersToClear<P extends PlatePrinter>(printers: P[], jobs: PlateJob[]): P[] {
  return printers.filter(p => p.confirmedIdle && p.awaitingPlateClear
    && !jobs.some(j => String(j.assigned_printer_id) === p.id
      && ['slicing', 'sliced', 'uploading', 'printing', 'paused'].includes(j.status)));
}

// ---- Sorting ----
export type SortKey = 'queue' | 'shortest' | 'longest' | 'newest';

export const SORT_LABELS: Record<SortKey, string> = {
  queue: 'Queue order', shortest: 'Shortest first', longest: 'Longest first', newest: 'Newest first',
};

const STATUS_ORDER: Record<string, number> = {
  printing: 0, paused: 0, slicing: 1, uploading: 1, queued: 2, blocked: 2, sliced: 2, complete: 3, failed: 4,
};

/** Running work first, then waiting, then finished (always); within a group, by `key`. */
export function sortJobs<J extends Pick<DisplayJob, 'status' | 'queuePosition' | 'estTime' | 'createdAt'>>(jobs: J[], key: SortKey): J[] {
  // A row added by a WS frame is partial (no created_at, no estimate yet): it must sort, never throw or yield NaN.
  const est = (j: J) => j.estTime || 0;
  const created = (j: J) => (j.createdAt as string | undefined) ?? '';
  const pos = (j: J) => j.queuePosition || 0;
  const within = (a: J, b: J): number => {
    if (key === 'shortest') return est(a) - est(b) || pos(a) - pos(b);
    if (key === 'longest') return est(b) - est(a) || pos(a) - pos(b);
    if (key === 'newest') return created(b).localeCompare(created(a)) || pos(a) - pos(b);
    return pos(a) - pos(b);
  };
  return [...jobs].sort((a, b) => ((STATUS_ORDER[a.status] ?? 9) - (STATUS_ORDER[b.status] ?? 9)) || within(a, b));
}

// ---- JobCardRich helpers ----
export function getErrorCategory(reason: string | null): string {
  if (!reason) return 'Unknown Error';
  const r = reason.toLowerCase();
  if (r.includes('slicing failed') || r.includes('slice failed')) return 'Slicing Error';
  if (r.includes('upload failed') || r.includes('upload reported failure')) return 'Upload Error';
  if (r.includes('start print failed') || r.includes('start print reported failure')) return 'Print Startup Error';
  return 'Queue Error';
}

export function getErrorMessage(reason: string | null): string {
  if (!reason) return 'An unexpected error occurred. Click for details.';
  // Strip common prefixes if present to make the card clean
  let msg = reason;
  const prefixes = [
    'slicing failed: ',
    'slicing failed:',
    'gcode upload failed: ',
    'gcode upload failed:',
    'start print failed: ',
    'start print failed:',
  ];
  for (const prefix of prefixes) {
    if (msg.toLowerCase().startsWith(prefix)) {
      msg = msg.slice(prefix.length);
      break;
    }
  }
  return msg;
}
