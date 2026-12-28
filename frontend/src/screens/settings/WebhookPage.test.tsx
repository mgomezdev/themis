import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { WebhookPage } from './WebhookPage';
import { stubFetch } from '../../test/fetchStub';

const URL = '/api/v1/settings/webhook';
const toggles = () => screen.getAllByRole('switch');
const on = () => toggles().filter(t => t.getAttribute('aria-checked') === 'true');

async function open(cfg: { events: string[]; enabled: boolean }) {
  const stored = { url: 'https://example.com/hook', has_secret: false, ...cfg };
  const api = stubFetch({ [`GET ${URL}`]: stored, [`PUT ${URL}`]: stored });
  render(<WebhookPage />);
  await screen.findByDisplayValue('https://example.com/hook');
  return api;
}

afterEach(() => vi.unstubAllGlobals());

describe('WebhookPage events', () => {
  it('shows every event off for a webhook that sends nothing, whatever filter is stored', async () => {
    await open({ events: ['job.complete'], enabled: false });
    expect(on()).toHaveLength(0);
  });

  it('shows every event on for a stored empty filter, which sends everything', async () => {
    await open({ events: [], enabled: true });
    expect(on()).toHaveLength(toggles().length);
  });

  it('offers a stored event it does not know, so it can be turned off too', async () => {
    const api = await open({ events: ['project.created'], enabled: true });
    await userEvent.click(screen.getByRole('switch', { name: 'Send project.created webhooks' }));
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(api.to('PUT', URL).map(c => c.body)).toEqual([{ events: [] }]));
  });

  it('saves no events when the last one is turned off, and says that sends nothing', async () => {
    const api = await open({ events: ['job.complete'], enabled: true });
    expect(on()).toHaveLength(1);
    await userEvent.click(on()[0]!);
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(api.to('PUT', URL).map(c => c.body)).toEqual([{ events: [] }]));
    expect(screen.getByText(/With every event off, nothing is sent/)).toBeTruthy();
  });
});
