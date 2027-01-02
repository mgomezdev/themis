import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { thumbSrcs } from '../../test/printerThumbs';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { EditPrinterModal } from './EditPrinterModal';
import { apiPrinter } from '../../test/apiFixtures';
import { jsonBodyOf } from '../../test/requestBody';
import { asPrinterId } from '../../api/ids';
import type { PrinterType } from '../../api/printers';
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

describe('EditPrinterModal type', () => {
  // Every Bambu model comes from one plugin, so the plugin's first model says nothing about this printer.
  const types = [{ plugin_id: 'bambu', model_id: 'a1', display_name: 'A1', connection_fields: [] }] as unknown as PrinterType[];
  const openBambu = (model_label: string | null) => {
    vi.stubGlobal('fetch', vi.fn((url: string) => Promise.resolve(new Response(JSON.stringify(
      /\/printers\/7$/.test(url) ? apiPrinter({ id: asPrinterId(7), name: 'Ventus', connection_config: {}, model_label })
        : url === '/api/v1/plugins' ? { plugins: [], selections: {} }
          : url.includes('slicer-versions') ? { providers: [] }
            : /\/profiles$/.test(url) ? { print_profiles: [], filament_profiles: [] } : []), { status: 200 }))));
    render(<EditPrinterModal printer={{ ...CARD, model: 'bambu', pluginId: 'bambu' }} printerTypes={types}
      onSaved={() => {}} onDeleted={() => {}} onClose={() => {}} />);
  };
  const shown = () => screen.getByText('Type').nextElementSibling!.textContent;

  it("shows the printer's own model, not the first model of its plugin", async () => {
    openBambu('Bambu Lab P1S');
    await waitFor(() => expect(shown()).toBe('Bambu Lab P1S'));
    expect(screen.queryByText('A1')).toBeNull();
  });

  it('falls back to the stored type for a printer without a known model', async () => {
    openBambu(null);
    await waitFor(() => expect(screen.getByRole('button', { name: /Save changes/ })).toBeEnabled());
    expect(shown()).toBe('bambu');
  });

  it('still shows the stored type when the printer cannot be read', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    vi.stubGlobal('fetch', vi.fn(() => Promise.reject(new Error('offline'))));
    render(<EditPrinterModal printer={{ ...CARD, model: 'bambu', pluginId: 'bambu' }} printerTypes={types}
      onSaved={() => {}} onDeleted={() => {}} onClose={() => {}} />);
    await waitFor(() => expect(shown()).toBe('bambu'));
  });
});

describe('EditPrinterModal credentials', () => {
  it('tests with the saved credential by naming the printer, and saves without it', async () => {
    const IP = { name: 'ip_address', label: 'IP Address', field_type: 'text' as const, required: true, default: null, placeholder: '', help_text: '', quick_add: false };
    const type = { plugin_id: 'snapmaker', connection_fields: [IP, { ...IP, name: 'token', label: 'Token', field_type: 'password' as const }] } as unknown as PrinterType;
    const fallback = vi.mocked(fetch).getMockImplementation()!;
    vi.mocked(fetch).mockImplementation((url, init) => /\/printers\/7$/.test(url as string) && !init?.method
      ? Promise.resolve(new Response(JSON.stringify(apiPrinter({ id: asPrinterId(7), name: 'lava', connection_config: { ip_address: '10.0.0.7' }, secrets_set: ['token'] }))))
      : /test-connection$/.test(url as string) ? Promise.resolve(new Response('{"ok":true,"error":null}')) : fallback(url, init));
    render(<EditPrinterModal printer={CARD} printerTypes={[type]} onSaved={() => {}} onDeleted={() => {}} onClose={() => {}} />);
    await waitFor(() => expect(screen.getByLabelText(/Token/)).toHaveAttribute('placeholder', expect.stringMatching(/^Saved/)));

    fireEvent.click(screen.getByRole('button', { name: /Test connection/ }));
    await screen.findByText('Connected');
    const test = vi.mocked(fetch).mock.calls.find(c => /test-connection$/.test(c[0] as string))!;
    expect(jsonBodyOf(test[1])).toEqual({ printer_type: 'snapmaker', connection_config: { ip_address: '10.0.0.7' }, printer_id: 7 });
    await save();
    expect(await patched()).toMatchObject({ connection_config: { ip_address: '10.0.0.7' } });
  });
});
