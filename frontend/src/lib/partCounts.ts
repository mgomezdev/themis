import type { Project } from '../api/projects';

export interface Counts { quantity: number; pending: number; inProgress: number; done: number }

/** Where an item's copies are. Pending is whatever is neither done nor on a plate under way. */
export function partCounts(item: Project['items'][number]): Counts {
  const done = Math.min(item.quantity_completed, item.quantity);
  const inProgress = item.quantity_in_progress;
  return { quantity: item.quantity, done, inProgress, pending: Math.max(item.quantity - done - inProgress, 0) };
}

export function totalCounts(items: Project['items']): Counts {
  return items.map(partCounts).reduce(
    (a, c) => ({ quantity: a.quantity + c.quantity, pending: a.pending + c.pending,
                 inProgress: a.inProgress + c.inProgress, done: a.done + c.done }),
    { quantity: 0, pending: 0, inProgress: 0, done: 0 });
}
