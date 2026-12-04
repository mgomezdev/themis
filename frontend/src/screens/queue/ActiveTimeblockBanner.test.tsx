import { describe, it, expect } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import { ActiveTimeblockBanner } from './ActiveTimeblockBanner';
import { stubFetch } from '../../test/fetchStub';

describe('ActiveTimeblockBanner (BIZ-402)', () => {
  it('says which block is reordering the queue and its threshold', async () => {
    stubFetch({ 'GET /api/v1/timeblocks/active': { active: { id: 1, name: 'Overnight', days: [0], start_time: '22:00', end_time: '06:00',
      long_job_minutes: 240, enabled: true, active: true } } });
    render(<ActiveTimeblockBanner />);
    const banner = await screen.findByRole('status', { name: 'Priority timeblock' });
    expect(banner.textContent).toContain('Overnight is active until 06:00');
    expect(banner.textContent).toContain('4 h or more start first');
  });

  it('shows nothing when no block is active', async () => {
    const api = stubFetch({ 'GET /api/v1/timeblocks/active': { active: null } });
    const { container } = render(<ActiveTimeblockBanner />);
    await waitFor(() => expect(api.calls).toHaveLength(1));
    expect(container.textContent).toBe('');
  });
});
