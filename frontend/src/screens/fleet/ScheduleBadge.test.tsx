import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { ScheduleBadge } from './ScheduleBadge';
import { scheduleNotice } from './scheduleNotice';
import { stubFetch, Reply } from '../../test/fetchStub';
import type { Printer } from '../../data/types';
import type { Schedule } from '../../api/schedules';

const NOW = Date.parse('2026-12-05T17:00:00Z');
const SCHED = { id: 2, name: 'Day shift', start_time: '08:00', end_time: '18:00', printer_ids: [1], available_now: true,
  next_event: { kind: 'end', at: '2026-12-05T18:00:00Z' } } as Schedule;
const P = { id: '1', status: 'idle', timeRemaining: 0, scheduleId: 2, schedulePaused: false } as unknown as Printer;

afterEach(() => vi.restoreAllMocks());

describe('ScheduleBadge (BIZ-403)', () => {
  it('says so for an unscheduled printer', () => {
    const { container } = render(<ScheduleBadge printer={{ ...P, scheduleId: null }} schedule={SCHED} onChanged={() => {}} now={NOW} />);
    expect(container.textContent).toBe('No schedule');
  });

  it('names the schedule, and warns only when the current print outlasts the window', () => {
    const { rerender } = render(<ScheduleBadge printer={{ ...P, status: 'printing', timeRemaining: 59 }} schedule={SCHED} onChanged={() => {}} now={NOW} />);
    expect(screen.getByText('On schedule: Day shift')).toBeTruthy();
    expect(screen.queryByText('Runs past schedule end')).toBeNull();                  // 59 min left, ends in 60
    rerender(<ScheduleBadge printer={{ ...P, status: 'printing', timeRemaining: 61 }} schedule={SCHED} onChanged={() => {}} now={NOW} />);
    expect(screen.getByText('Runs past schedule end')).toBeTruthy();
    rerender(<ScheduleBadge printer={{ ...P, status: 'idle', timeRemaining: 61 }} schedule={SCHED} onChanged={() => {}} now={NOW} />);
    expect(screen.queryByText('Runs past schedule end')).toBeNull();                  // not printing
    rerender(<ScheduleBadge printer={{ ...P, status: 'printing', timeRemaining: 61 }}
                            schedule={{ ...SCHED, next_event: { kind: 'start', at: SCHED.next_event.at } }} onChanged={() => {}} now={NOW} />);
    expect(screen.queryByText('Runs past schedule end')).toBeNull();                  // next event turns the queue on
  });

  it('a paused schedule offers Resume, asking whether to apply the window now or from the next event', async () => {
    const api = stubFetch({ 'POST /api/v1/printers/1/schedule/resume': { printer_id: 1, schedule_id: 2, queue_on: true, schedule_paused: false } });
    const onChanged = vi.fn();
    render(<ScheduleBadge printer={{ ...P, schedulePaused: true }} schedule={SCHED} onChanged={onChanged} now={NOW} />);
    expect(screen.getByText('Schedule paused')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Resume schedule' }));
    fireEvent.click(screen.getByRole('button', { name: 'From next event' }));
    await waitFor(() => expect(onChanged).toHaveBeenCalledTimes(1));
    fireEvent.click(screen.getByRole('button', { name: 'Resume schedule' }));
    fireEvent.click(screen.getByRole('button', { name: 'Apply window now' }));
    await waitFor(() => expect(onChanged).toHaveBeenCalledTimes(2));
    expect(api.to('POST', '/api/v1/printers/1/schedule/resume').map(c => c.body)).toEqual([{ apply_now: false }, { apply_now: true }]);
  });

  it('shows a refused resume', async () => {
    stubFetch({ 'POST /api/v1/printers/1/schedule/resume': new Reply(409, { detail: 'This printer has no availability schedule' }) });
    render(<ScheduleBadge printer={{ ...P, schedulePaused: true }} schedule={SCHED} onChanged={() => {}} now={NOW} />);
    fireEvent.click(screen.getByRole('button', { name: 'Resume schedule' }));
    fireEvent.click(screen.getByRole('button', { name: 'Apply window now' }));
    expect((await screen.findByRole('alert')).textContent).toContain('no availability schedule');
  });
});

describe('scheduleNotice (BIZ-403)', () => {
  it('explains what a manual queue switch does to the schedule', () => {
    expect(scheduleNotice(true, false, undefined)).toBeNull();
    expect(scheduleNotice(false, false, SCHED)).toMatch(/paused for this printer/);
    expect(scheduleNotice(true, true, SCHED)).toMatch(/stays paused until you resume/);
    expect(scheduleNotice(true, false, SCHED)).toBeNull();                                       // inside the window
    expect(scheduleNotice(true, false, { ...SCHED, available_now: false })).toMatch(/^Outside "Day shift" \(08:00–18:00\)/);
  });
});
