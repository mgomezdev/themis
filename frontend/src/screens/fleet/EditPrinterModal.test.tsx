import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { thumbSrcs } from '../../test/printerThumbs';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { EditPrinterModal } from './EditPrinterModal';
import { apiPrinter } from '../../test/apiFixtures';
import { jsonBodyOf } from '../../test/requestBody';
import { asPrinterId } from '../../api/ids';
import type { Printer } from '../../data/types';

const CARD = { id: '7', name: 'lava', model: 'u1', pluginId: 'snapmaker', badge: 'U1', accent: '#fff' } as unknown as Printer;

afterEach(() => { vi.unstubAllGlobals(); });

let stored: string | null;
beforeEach(() => {
  vi.restoreAllMocks();
  stored = null;
  vi.stubGlobal('fetch', vi.fn((url: string, init?: RequestInit) => {
    const json = (body: unknown) => Promise.resolve(new Response(JSON.stringify(body), { status: 200 }));
    const printer = apiPrinter({ id: asPrinterId(7), name: 'lava', connection_config: {}, default_process_profile: stored });
    if (/\/printers\/7\/profiles$/.test(url)) return json({ print_profiles: ['0.20 Standard', '0.12 Fine'], filament_profiles: [] });
    if (/\/printers\/7$/.test(url)) return json(printer);
    if (url === '/api/v1/plugins') return json({ plugins: [], selections: {} });
    if (url.includes('slicer-versions')) return json({ providers: [] });
    return json(init?.method ? {} : []);
  }));
});

const open = () => render(<EditPrinterModal printer={CARD} printerTypes={[]} onSaved={() => {}} onDeleted={() => {}} onClose={() => {}} />);
const save = async () => {
  const button = screen.getByRole('button', { name: /Save changes/ });
  await waitFor(() => expect(button).toBeEnabled());
  fireEvent.click(button);
};
const patched = async () => {
  const find = () => vi.mocked(fetch).mock.calls.find(c => /\/printers\/7$/.test(c[0] as string) && (c[1] as RequestInit)?.method === 'PATCH');
  await waitFor(() => expect(find()).toBeTruthy());
  return jsonBodyOf<{ default_process_profile: string | null }>(find()![1]);
};

describe('EditPrinterModal picture', () => {
  it('shows the printer being edited, moving while it prints', async () => {
    const modal = (status: Printer['status']) => <EditPrinterModal printer={{ ...CARD, status }} printerTypes={[]} onSaved={() => {}} onDeleted={() => {}} onClose={() => {}} />;
    const { rerender } = render(modal('paused'));
    await screen.findByRole('option', { name: '0.12 Fine' });
    expect(thumbSrcs()).toEqual(['/api/v1/printers/7/image']);
    rerender(modal('printing'));
    expect(thumbSrcs()).toEqual(['/api/v1/printers/7/image?animated=true']);
  });
});

describe('EditPrinterModal default process profile', () => {
  it('saves the chosen profile', async () => {
    open();
    await screen.findByRole('option', { name: '0.12 Fine' });
    const select = screen.getByLabelText('Default process profile');
    await waitFor(() => expect(select).toBeEnabled());
    fireEvent.change(select, { target: { value: '0.12 Fine' } });
    await save();
    expect((await patched()).default_process_profile).toBe('0.12 Fine');
  });

  it('keeps a stored default the catalog no longer lists', async () => {
    stored = 'Old preset';
    open();
    await waitFor(() => expect(screen.getByLabelText('Default process profile')).toHaveValue('Old preset'));
    await save();
    expect((await patched()).default_process_profile).toBe('Old preset');
  });

  it('clears the default with none', async () => {
    stored = '0.20 Standard';
    open();
    const select = await screen.findByLabelText('Default process profile');
    await waitFor(() => expect(select).toHaveValue('0.20 Standard'));
    fireEvent.change(select, { target: { value: '' } });
    await save();
    expect((await patched()).default_process_profile).toBeNull();
  });
});
