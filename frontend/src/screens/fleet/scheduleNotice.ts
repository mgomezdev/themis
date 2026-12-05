// BIZ-403: what switching a scheduled printer's queue by hand does to its availability schedule.
import type { Schedule } from '../../api/schedules';

export function scheduleNotice(turningOn: boolean, wasPaused: boolean, schedule: Schedule | undefined): string | null {
  if (!schedule) return null;
  if (!turningOn) {
    return `Schedule "${schedule.name}" is paused for this printer: it won't switch the queue back on until you resume it.`;
  }
  if (wasPaused) {
    return `Queue on. Schedule "${schedule.name}" stays paused until you resume it.`;
  }
  if (!schedule.available_now) {
    return `Outside "${schedule.name}" (${schedule.start_time}–${schedule.end_time}): the queue stays on until the schedule's next event.`;
  }
  return null;
}
