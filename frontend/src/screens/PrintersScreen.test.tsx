import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { apiPrinter } from '../test/apiFixtures';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { PrintersScreen, EditForm } from './PrintersScreen';
import type { PrinterType } from '../api/printers';
import { mkPlugin, mkSpool, pluginsBody } from '../test/inventoryFixtures';
import { resetPluginStore } from '../api/plugins';
import { printerType } from '../test/printerTypes';

const wrapper = ({ children }: { children: React.ReactNode }) => (
  <MemoryRouter>{children}</MemoryRouter>
);

const mockPrinters = [
  {
    id: 1,
    name: 'Forge',
    printer_type: 'bambu',
    plugin_id: 'bambu',
    manufacturer_id: 'bambu',
    model_id: 'p1s',
    connection_config: { ip_address: '192.168.1.100', access_code: '12345678', serial_number: 'SN001' },
    awaiting_plate_clear: false,
    orca_printer_profiles: [],
    machine_profile_override: null,
    enabled: true,
    connected: true,
    loaded_filaments: [],
    build_plate_type: null,
    no_snapshots_while_idle: false,
    bed_x_mm: 256,
    bed_y_mm: 256,
    quiet_start: null,
    quiet_end: null,
  },
];

const mockTypes = [
  printerType({
    plugin_id: 'bambu', manufacturer_id: 'bambu', manufacturer_name: 'Bambu Lab', model_id: 'p1s', display_name: 'P1S',
    connection_fields: [
      { name: 'ip_address', label: 'IP Address', field_type: 'text', required: true, default: null, placeholder: '192.168.1.x', help_text: '', quick_add: false },
      { name: 'access_code', label: 'Access Code', field_type: 'password', required: true, default: null, placeholder: '', help_text: '', quick_add: false },
      { name: 'serial_number', label: 'Serial Number', field_type: 'text', required: true, default: null, placeholder: '', help_text: '', quick_add: false },
    ],
  }),
];

function makeFetch(url: string) {
  if (url.includes('/types')) return Promise.resolve({ ok: true, json: () => Promise.resolve(mockTypes) });
  if (url === '/api/v1/printers') return Promise.resolve({ ok: true, json: () => Promise.resolve(mockPrinters) });
  if (url.includes('/orca-machine-catalog')) return Promise.resolve({ ok: true, json: () => Promise.resolve([]) });
  if (url === '/api/v1/plugins') return Promise.resolve({ ok: true, json: () => Promise.resolve({ plugins: [], selections: {} }) });
  if (url.includes('/profiles')) return Promise.resolve({ ok: true, json: () => Promise.resolve({ print_profiles: [], filament_profiles: [] }) });
  return Promise.resolve({ ok: true, json: () => Promise.resolve({}) });
}

beforeEach(() => {
  vi.stubGlobal('fetch', vi.fn((url: string) => makeFetch(url)));
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('PrintersScreen', () => {
  it('renders fetched printer name', async () => {
    render(<PrintersScreen />, { wrapper });
    await waitFor(() => expect(screen.getByText('Forge')).toBeTruthy());
  });

  it('shows Add printer button', async () => {
    render(<PrintersScreen />, { wrapper });
    await waitFor(() => expect(screen.getByRole('button', { name: /add printer/i })).toBeTruthy());
  });

  it('shows online count in header subtitle', async () => {
    render(<PrintersScreen />, { wrapper });
    await waitFor(() => expect(screen.getByText(/1 connected/i)).toBeTruthy());
  });

  it('clicking Add printer shows wizard step 1 with the manufacturer and model pickers', async () => {
    const user = userEvent.setup();
    render(<PrintersScreen />, { wrapper });
    await waitFor(() => screen.getByRole('button', { name: /add printer/i }));
    await user.click(screen.getByRole('button', { name: /add printer/i }));
    await waitFor(() => expect(screen.getByText('Bambu Lab')).toBeTruthy());
  });

  it('wizard advances to step 2', async () => {
    const user = userEvent.setup();
    render(<PrintersScreen />, { wrapper });
    await waitFor(() => screen.getByRole('button', { name: /add printer/i }));
    await user.click(screen.getByRole('button', { name: /add printer/i }));
    await waitFor(() => screen.getByText('Bambu Lab'));
    await user.click(screen.getByRole('button', { name: /next/i }));
    await waitFor(() => expect(screen.getByText(/IP Address/i)).toBeTruthy());
  });

  it('shows no-filament placeholder when loaded_filaments is empty', async () => {
    render(<PrintersScreen />, { wrapper });
    await waitFor(() => expect(screen.getByText(/— no filament/i)).toBeTruthy());
  });

  it('shows filament swatch when loaded_filaments is populated', async () => {
    vi.stubGlobal('fetch', vi.fn((url: string) => {
      if (url.includes('/types')) return Promise.resolve({ ok: true, json: () => Promise.resolve(mockTypes) });
      return Promise.resolve({ ok: true, json: () => Promise.resolve([{
        ...mockPrinters[0],
        loaded_filaments: [{ slot: 0, filament_id: null, name: 'Bambu PLA', type: 'PLA', color: '#ff0000' }],
      }]) });
    }));
    render(<PrintersScreen />, { wrapper });
    await waitFor(() => expect(document.querySelector('[title="Bambu PLA (PLA)"]')).toBeTruthy());
  });

  it('shows loaded filaments section in edit form', async () => {
    const user = userEvent.setup();
    render(<PrintersScreen />, { wrapper });
    await waitFor(() => screen.getByText('Forge'));
    await user.click(screen.getByRole('button', { name: /edit/i }));
    await waitFor(() => expect(screen.getByText(/loaded filaments/i)).toBeTruthy());
  });

  it('can add a slot in the edit form', async () => {
    const user = userEvent.setup();
    render(<PrintersScreen />, { wrapper });
    await waitFor(() => screen.getByText('Forge'));
    await user.click(screen.getByRole('button', { name: /edit/i }));
    await waitFor(() => screen.getByText(/loaded filaments/i));
    await user.click(screen.getByRole('button', { name: /add slot/i }));
    await waitFor(() => expect(screen.getByPlaceholderText(/filament name/i)).toBeTruthy());
  });

  it('PATCH includes loaded_filaments on save', async () => {
    const calls: [string, RequestInit | undefined][] = [];
    vi.stubGlobal('fetch', vi.fn((url: string, init?: RequestInit) => {
      calls.push([url, init]);
      if (url.includes('/types')) return Promise.resolve({ ok: true, json: () => Promise.resolve(mockTypes) });
      if (init?.method === 'PATCH') return Promise.resolve({ ok: true, json: () => Promise.resolve({ ...mockPrinters[0] }) });
      return Promise.resolve({ ok: true, json: () => Promise.resolve(mockPrinters) });
    }));
    const user = userEvent.setup();
    render(<PrintersScreen />, { wrapper });
    await waitFor(() => screen.getByText('Forge'));
    await user.click(screen.getByRole('button', { name: /edit/i }));
    await waitFor(() => screen.getByText(/loaded filaments/i));
    await user.click(screen.getByRole('button', { name: /save/i }));
    await waitFor(() => {
      const patchCall = calls.find(([, init]) => init?.method === 'PATCH');
      expect(patchCall).toBeTruthy();
      const body = JSON.parse(patchCall![1]!.body as string);
      expect(body).toHaveProperty('loaded_filaments');
      expect(Array.isArray(body.loaded_filaments)).toBe(true);
    });
  });

  it('renders slot with filament_id null without error', async () => {
    vi.stubGlobal('fetch', vi.fn((url: string) => {
      if (url.includes('/types')) return Promise.resolve({ ok: true, json: () => Promise.resolve(mockTypes) });
      return Promise.resolve({ ok: true, json: () => Promise.resolve([{
        ...mockPrinters[0],
        loaded_filaments: [{ slot: 0, filament_id: null, name: 'Generic PLA', type: 'PLA', color: '#888888' }],
      }]) });
    }));
    render(<PrintersScreen />, { wrapper });
    await waitFor(() => expect(document.querySelector('[title="Generic PLA (PLA)"]')).toBeTruthy());
  });
});

// ── Integration: EditForm + SlotSpoolPicker spool selection ───────────────────

const INTEGRATION_PRINTER = apiPrinter({
  id: 7,
  name: 'Prism',
  printer_type: 'bambu',
  plugin_id: 'bambu',
  manufacturer_id: 'bambu',
  model_id: 'p1s',
  model_uuid: null,
  connection_config: { ip_address: '192.168.2.50', access_code: 'xyz', serial_number: 'SN007' },
  awaiting_plate_clear: false,
  orca_printer_profiles: [],
  machine_profile_override: null,
  nozzle_variant: null,
  machine_profile: null,
  machine_profile_reason: null,
  model_label: null,
  enabled: true,
  queue_on: true, configured: true, config_error: null,
  connected: true,
  loaded_filaments: [{ slot: 0, filament_id: null, name: 'Slot 1', type: '', color: '', filament_profile: null, spoolman_spool_id: null }],
  build_plate_type: null,
  no_snapshots_while_idle: false,
  bed_x_mm: 256,
  bed_y_mm: 256,
  machine_rate_per_hour: null,
  preferred_slicer_plugin_id: null, slice_overrides: {}, default_process_profile: null, single_colour_only: false, bed_z_mm: null, waiver_flag_at: 0, waiver_stop_at: 0, test_print_job_id: null,
  quiet_start: null,
  quiet_end: null,
});

const INTEGRATION_TYPES: PrinterType[] = [
  printerType({
    plugin_id: 'bambu', manufacturer_id: 'bambu', manufacturer_name: 'Bambu Lab', model_id: 'p1s', display_name: 'P1S',
    connection_fields: [
      { name: 'ip_address', label: 'IP Address', field_type: 'text', required: true, default: null, placeholder: '192.168.1.x', help_text: '', quick_add: false },
    ],
  }),
];

const INTEGRATION_SPOOL = mkSpool('7', {
  remaining_g: 800,
  material: { vendor: 'Bambu', name: 'Basic White PLA', material: 'PLA', color_hex: '#FFFFFF' },
});

describe('PrintersScreen EditForm + SlotSpoolPicker integration', () => {
  let patchCalls: Array<[string, RequestInit]>;

  beforeEach(() => {
    resetPluginStore();
    patchCalls = [];
    vi.stubGlobal('fetch', vi.fn((url: string, init?: RequestInit) => {
      if (init?.method === 'PATCH') {
        patchCalls.push([url, init as RequestInit]);
        return Promise.resolve({ ok: true, json: () => Promise.resolve(INTEGRATION_PRINTER) });
      }
      if (url === '/api/v1/plugins') {
        return Promise.resolve({ ok: true, json: () => Promise.resolve(pluginsBody(mkPlugin({ id: 'spoolman' }))) });
      }
      if (url === '/api/v1/inventory/spools') {
        return Promise.resolve({ ok: true, json: () => Promise.resolve({ provider: 'spoolman', stale: false, as_of: '2026-01-01T00:00:00Z', items: [INTEGRATION_SPOOL] }) });
      }
      if (url === '/api/v1/inventory/materials') {
        return Promise.resolve({ ok: true, json: () => Promise.resolve({ provider: 'spoolman', stale: false, as_of: '2026-01-01T00:00:00Z', items: [] }) });
      }
      if (url.includes('orca-machine-catalog')) {
        return Promise.resolve({ ok: true, json: () => Promise.resolve([]) });
      }
      if (url.match(/\/api\/v1\/printers\/\d+\/profiles/)) {
        return Promise.resolve({ ok: true, json: () => Promise.resolve({ print_profiles: [], filament_profiles: [] }) });
      }
      return Promise.resolve({ ok: true, json: () => Promise.resolve({}) });
    }));
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('saves correct spool fields when a spool is selected in EditForm', async () => {
    const user = userEvent.setup();
    const onSave = vi.fn();
    const onCancel = vi.fn();

    render(
      <MemoryRouter>
        <EditForm
          printer={INTEGRATION_PRINTER}
          types={INTEGRATION_TYPES}
          onSave={onSave}
          onCancel={onCancel}
        />
      </MemoryRouter>
    );

    // Wait for the spool combobox to appear (after useSpools fetches)
    const searchInput = await screen.findByPlaceholderText('Search spools…');

    // Focus to open dropdown, then pick the spool via mouseDown
    fireEvent.focus(searchInput);
    const spoolOption = await screen.findByText(/#7 Bambu Basic White PLA PLA/);
    fireEvent.mouseDown(spoolOption);

    // Save
    await user.click(screen.getByRole('button', { name: /save/i }));

    // Verify PATCH was called with the correct spool fields
    expect(patchCalls.length).toBeGreaterThan(0);
    const body = JSON.parse(patchCalls[0]![1].body as string);
    const slot = body.loaded_filaments[0];
    expect(slot.inventory).toEqual({ provider: 'spoolman', spool_ref: '7' });
    expect(slot.type).toBe('PLA');
    expect(slot.color).toBe('#FFFFFF');
  });
});
