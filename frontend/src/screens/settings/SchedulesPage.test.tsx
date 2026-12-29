import { describe, it, expect, vi, afterEach } from 'vitest';
import { thumbSrcs } from '../../test/printerThumbs';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { SchedulesPage } from './SchedulesPage';
import { stubFetch, Reply } from '../../test/fetchStub';

const SCHED = { id: 2, name: 'Day shift', start_time: '08:00', end_time: '18:00', printer_ids: [1], available_now: true,
  next_event: { kind: 'end', at: '2026-12-05T18:00:00+00:00' } };
const PRINTERS = [{ id: 1, name: 'Atlas', schedule_id: 2 }, { id: 5, name: 'Boreas', schedule_id: 7 }, { id: 6, name: 'Ceres', schedule_id: null }];
const OTHER = { ...SCHED, id: 7, name: 'Nights', start_time: '20:00', end_time: '06:00', printer_ids: [5], available_now: false };

afterEach(() => vi.restoreAllMocks());

describe('SchedulesPage (BIZ-403)', () => {
  it('lists schedules with their window, printers and whether the window is open now', async () => {
    stubFetch({ 'GET /api/v1/schedules': [SCHED, OTHER], 'GET /api/v1/printers': PRINTERS });
    render(<SchedulesPage />);
    expect(await screen.findByText('Day shift')).toBeTruthy();
    expect(screen.getByText('08:00–18:00 · Atlas')).toBeTruthy();
    expect(screen.getByText('20:00–06:00 · Boreas')).toBeTruthy();
    expect(screen.getAllByText('In window')).toHaveLength(1);
  });

  it('creates a schedule for the ticked printers, leaving their queues alone by default', async () => {
    const api = stubFetch({ 'GET /api/v1/schedules': [OTHER], 'GET /api/v1/printers': PRINTERS, 'POST /api/v1/schedules': SCHED });
    render(<SchedulesPage />);
    fireEvent.click(await screen.findByRole('button', { name: 'Add schedule' }));
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: '  Early ' } });
    fireEvent.change(screen.getByLabelText('Queue on at'), { target: { value: '06:30' } });
    fireEvent.change(screen.getByLabelText('Queue off at'), { target: { value: '14:00' } });
    expect(thumbSrcs()).toEqual(['/api/v1/printers/1/image', '/api/v1/printers/5/image', '/api/v1/printers/6/image']);
    fireEvent.click(screen.getByRole('checkbox', { name: /Ceres/ }));
    fireEvent.click(screen.getByRole('checkbox', { name: /Boreas/ }));
    expect(screen.getByText('(now on “Nights”; moves here)')).toBeTruthy();       // its current schedule is shown
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(api.to('POST', '/api/v1/schedules')[0]?.body).toEqual({
      name: 'Early', start_time: '06:30', end_time: '14:00', printer_ids: [5, 6], apply_now: false }));
    await waitFor(() => expect(api.to('GET', '/api/v1/schedules')).toHaveLength(2));
  });

  it('sends apply_now when the person picks "apply the window now" on edit', async () => {
    const api = stubFetch({ 'GET /api/v1/schedules': [SCHED], 'GET /api/v1/printers': PRINTERS, 'PATCH /api/v1/schedules/2': SCHED });
    render(<SchedulesPage />);
    fireEvent.click(await screen.findByRole('button', { name: 'Edit' }));
    expect(screen.getByRole<HTMLInputElement>('checkbox', { name: /Atlas/ }).checked).toBe(true);
    expect(screen.queryByText(/moves here/)).toBeNull();                     // Atlas is on this schedule already
    fireEvent.change(screen.getByLabelText('Queue off at'), { target: { value: '17:00' } });
    fireEvent.click(screen.getByLabelText(/Apply the window now/));
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(api.to('PATCH', '/api/v1/schedules/2')[0]?.body).toEqual({
      name: 'Day shift', start_time: '08:00', end_time: '17:00', printer_ids: [1], apply_now: true }));
  });

  it('refuses an empty window or a blank name', async () => {
    stubFetch({ 'GET /api/v1/schedules': [], 'GET /api/v1/printers': [] });
    render(<SchedulesPage />);
    fireEvent.click(await screen.findByRole('button', { name: 'Add schedule' }));
    const save = screen.getByRole<HTMLButtonElement>('button', { name: 'Save' });
    expect(save.disabled).toBe(false);
    fireEvent.change(screen.getByLabelText('Queue off at'), { target: { value: '08:00' } });
    expect(save.disabled).toBe(true);
    expect(screen.getByText('Start and end must differ.')).toBeTruthy();
    fireEvent.change(screen.getByLabelText('Queue off at'), { target: { value: '09:00' } });
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: '  ' } });
    expect(save.disabled).toBe(true);
  });

  it('shows the server refusal and keeps the form open', async () => {
    stubFetch({ 'GET /api/v1/schedules': [], 'GET /api/v1/printers': [],
      'POST /api/v1/schedules': new Reply(422, { detail: 'Unknown printer id(s): 9' }) });
    render(<SchedulesPage />);
    fireEvent.click(await screen.findByRole('button', { name: 'Add schedule' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect((await screen.findByRole('alert')).textContent).toContain('Unknown printer id(s): 9');
    expect(screen.getByRole('button', { name: 'Save' })).toBeTruthy();
  });

  it('deletes after confirming', async () => {
    const api = stubFetch({ 'GET /api/v1/schedules': [SCHED], 'GET /api/v1/printers': PRINTERS, 'DELETE /api/v1/schedules/2': { deleted: 2 } });
    render(<SchedulesPage />);
    // Keep backs out without deleting and puts focus back on the button
    fireEvent.click(await screen.findByRole('button', { name: 'Delete Day shift' }));
    expect(screen.getByRole('group', { name: /Delete the schedule "Day shift"\?/ })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Keep' }));
    expect(api.to('DELETE', '/api/v1/schedules/2')).toHaveLength(0);
    await waitFor(() => expect(screen.getByRole('button', { name: 'Delete Day shift' })).toHaveFocus());
    // the second time, confirm
    fireEvent.click(screen.getByRole('button', { name: 'Delete Day shift' }));
    fireEvent.click(screen.getByRole('button', { name: 'Delete' }));
    await waitFor(() => expect(api.to('DELETE', '/api/v1/schedules/2')).toHaveLength(1));
  });
});
