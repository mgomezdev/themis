// Which finished jobs can have their plate results reported.
import type { ApiHistoryJob } from '../api/queue';

export type ResultsJob = Pick<ApiHistoryJob, 'status' | 'outcome' | 'project_id' | 'project_item_quantities'>;

export const reportable = (j: ResultsJob) =>
  (j.status === 'complete' || j.status === 'failed') && j.project_id !== null && j.project_item_quantities !== null;

/** Finished, has parts to count, and nobody has said what came off the plate. A job that failed with no printer never
 *  started (upload or start error), so there is no plate to ask about. */
export const needsResults = (j: ResultsJob & Pick<ApiHistoryJob, 'assigned_printer_id'>) =>
  reportable(j) && j.outcome === null && (j.status === 'complete' || j.assigned_printer_id !== null);
