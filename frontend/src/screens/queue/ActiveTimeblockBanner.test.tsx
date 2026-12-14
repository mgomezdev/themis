import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import { ActiveTimeblockBanner } from './ActiveTimeblockBanner';
import { stubFetch } from '../../test/fetchStub';
import { formatTimeLeft } from '../../api/timeblockFormat';

const BLOCK = { id: 1, name: 'Overnight', days: [0], start_time: '22:00', end_time: '06:00', long_job_minutes: 240, enabled: true,
                active: true };

afterEach(() => { vi.restoreAllMocks(); });

describe('ActiveTimeblockBanner (BIZ-402)', () => {
  it('shows the window, the time left and how many waiting jobs start first or wait', async () => {
    vi.spyOn(Date, 'now').mockReturnValue(Date.parse('2026-12-08T03:45:00Z'));
    stubFetch({ 'GET /api/v1/timeblocks/active': { active: BLOCK, starts_at: '2026-12-07T22:00:00+00:00',
      ends_at: '2026-12-08T06:00:00+00:00', long_waiting: 3, short_waiting: 1 } });
    render(<ActiveTimeblockBanner />);
    const banner = await screen.findByRole('status', { name: 'Priority timeblock' });
    expect(banner.textContent).toContain('Overnight 22:00–06:00 · 2 h 15 min left');
    expect(banner.textContent).toContain('3 jobs of 4 h or more start first; 1 shorter waits unless no long job fits a printer.');
  });

  it('says the queue runs in order when no long job is waiting', async () => {
    stubFetch({ 'GET /api/v1/timeblocks/active': { active: BLOCK, starts_at: null, ends_at: null, long_waiting: 0, short_waiting: 4 } });
    render(<ActiveTimeblockBanner />);
    const banner = await screen.findByRole('status', { name: 'Priority timeblock' });
    expect(banner.textContent).toContain('No waiting job is 4 h or more, so the queue runs in order.');
  });

  it('shows nothing when no block is active', async () => {
    const api = stubFetch({ 'GET /api/v1/timeblocks/active': { active: null } });
    const { container } = render(<ActiveTimeblockBanner />);
    await waitFor(() => expect(api.calls).toHaveLength(1));
    expect(container.textContent).toBe('');
  });
});

describe('formatTimeLeft', () => {
  it.each([
    ['2026-12-08T06:00:00Z', '2 h 15 min left'], ['2026-12-08T05:45:00Z', '2 h left'], ['2026-12-08T04:05:00Z', '20 min left'],
    ['2026-12-08T03:00:00Z', 'ending'],
  ])('%s → %s', (ends, text) => {
    expect(formatTimeLeft(ends, Date.parse('2026-12-08T03:45:00Z'))).toBe(text);
  });
});
