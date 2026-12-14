// Project progress (BIZ-423): items done, counting every copy; job counts for a project with jobs but no items.

/** The item-progress fields every project summary carries (BIZ-423): every copy counts. */
export interface ItemCounts {
  items_total: number;
  items_complete: number;
  items_failed: number;
  items_held: number;
  items_percent: number | null;
  /** Job counts, the fallback for a project with jobs but no items (jobs linked by hand, older projects). */
  jobs_total?: number;
  jobs_complete?: number;
}

/** Done / total for filters: items when the project has any, else its jobs. */
export function progressCounts(p: ItemCounts): { done: number; total: number } {
  if (p.items_total > 0) return { done: p.items_complete, total: p.items_total };
  return { done: p.jobs_complete ?? 0, total: p.jobs_total ?? 0 };
}
