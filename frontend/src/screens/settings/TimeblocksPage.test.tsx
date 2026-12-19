import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { TimeblocksPage } from './TimeblocksPage';
import { formatDays, formatThreshold } from '../../api/timeblockFormat';
import { stubFetch } from '../../test/fetchStub';

const BLOCK = { id: 3, name: 'Overnight', days: [0, 1, 2, 3, 4], start_time: '22:00', end_time: '06:00', long_job_minutes: 240,
  enabled: true, active: true };

afterEach(() => vi.restoreAllMocks());

describe('TimeblocksPage (BIZ-402)', () => {
  it('lists blocks with their window, threshold and whether they are active', async () => {
    stubFetch({ 'GET /api/v1/timeblocks': [BLOCK, { ...BLOCK, id: 4, name: 'Weekend', days: [5, 6], enabled: false, active: false, long_job_minutes: 90 }] });
    render(<TimeblocksPage />);
    expect(await screen.findByText('Overnight')).toBeTruthy();
    expect(screen.getByText('Mon, Tue, Wed, Thu, Fri · 22:00–06:00 · long jobs ≥ 4 h first')).toBeTruthy();
    expect(screen.getByText('Sat, Sun · 22:00–06:00 · long jobs ≥ 90 min first')).toBeTruthy();
    expect(screen.getAllByText('Active now')).toHaveLength(1);
    expect(screen.getByText('Off')).toBeTruthy();
  });

  it('creates a block from the form, converting the hours threshold to minutes', async () => {
    const api = stubFetch({ 'GET /api/v1/timeblocks': [], 'POST /api/v1/timeblocks': { ...BLOCK, id: 9 } });
    render(<TimeblocksPage />);
    fireEvent.click(await screen.findByRole('button', { name: 'Add timeblock' }));
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: '  Late shift ' } });
    fireEvent.click(screen.getByLabelText('Sat'));                     // untick Saturday and Sunday
    fireEvent.click(screen.getByLabelText('Sun'));
    fireEvent.change(screen.getByLabelText('From'), { target: { value: '20:30' } });
    fireEvent.change(screen.getByLabelText('Until'), { target: { value: '07:00' } });
    fireEvent.change(screen.getByLabelText('Long job = at least (hours)'), { target: { value: '2.5' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(api.to('POST', '/api/v1/timeblocks')[0]?.body).toEqual({
      name: 'Late shift', days: [0, 1, 2, 3, 4], start_time: '20:30', end_time: '07:00', long_job_minutes: 150, enabled: true }));
    await waitFor(() => expect(api.to('GET', '/api/v1/timeblocks')).toHaveLength(2));       // reloaded after saving
  });

  it('refuses to save with no days or a non-numeric threshold', async () => {
    stubFetch({ 'GET /api/v1/timeblocks': [] });
    render(<TimeblocksPage />);
    fireEvent.click(await screen.findByRole('button', { name: 'Add timeblock' }));
    const save = screen.getByRole('button', { name: 'Save' });
    fireEvent.change(screen.getByLabelText('Long job = at least (hours)'), { target: { value: 'abc' } });
    expect((save as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(screen.getByLabelText('Long job = at least (hours)'), { target: { value: '3' } });
    expect((save as HTMLButtonElement).disabled).toBe(false);
    fireEvent.change(screen.getByLabelText('Until'), { target: { value: '' } });
    expect((save as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(screen.getByLabelText('Until'), { target: { value: '06:00' } });
    for (const d of ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']) fireEvent.click(screen.getByLabelText(d));
    expect((save as HTMLButtonElement).disabled).toBe(true);
  });

  it('toggles, edits and deletes (after confirming) a block', async () => {
    const api = stubFetch({
      'GET /api/v1/timeblocks': [BLOCK], 'PATCH /api/v1/timeblocks/3': BLOCK, 'DELETE /api/v1/timeblocks/3': { deleted: 3 },
    });
    render(<TimeblocksPage />);
    fireEvent.click(await screen.findByLabelText('Enable Overnight'));
    await waitFor(() => expect(api.to('PATCH', '/api/v1/timeblocks/3')[0]?.body).toEqual({ enabled: false }));

    await waitFor(() => expect(screen.getByRole<HTMLButtonElement>('button', { name: 'Edit' }).disabled).toBe(false));
    fireEvent.click(screen.getByRole('button', { name: 'Edit' }));
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Nights' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(api.to('PATCH', '/api/v1/timeblocks/3')[1]?.body).toEqual({
      name: 'Nights', days: [0, 1, 2, 3, 4], start_time: '22:00', end_time: '06:00', long_job_minutes: 240, enabled: true }));

    fireEvent.click(await screen.findByRole('button', { name: 'Delete Overnight' }));
    expect(api.to('DELETE', '/api/v1/timeblocks/3')).toHaveLength(0);
    fireEvent.click(screen.getByRole('button', { name: 'Delete' }));
    await waitFor(() => expect(api.to('DELETE', '/api/v1/timeblocks/3')).toHaveLength(1));
  });

  it('shows the server error when a save is refused', async () => {
    const { Reply } = await import('../../test/fetchStub');
    stubFetch({ 'GET /api/v1/timeblocks': [], 'POST /api/v1/timeblocks': new Reply(422, { detail: [{ msg: 'bad time' }] }) });
    render(<TimeblocksPage />);
    fireEvent.click(await screen.findByRole('button', { name: 'Add timeblock' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect((await screen.findByRole('alert')).textContent).toBe('bad time');
  });

  it('formats days and thresholds', () => {
    expect(formatDays([0, 1, 2, 3, 4, 5, 6])).toBe('Every day');
    expect(formatThreshold(120)).toBe('2 h');
    expect(formatThreshold(45)).toBe('45 min');
  });
});
