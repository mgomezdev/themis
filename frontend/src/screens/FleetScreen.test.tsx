import { render, screen, waitFor, act, fireEvent, within } from '@testing-library/react';
import { fleetPrinter } from '../test/apiFixtures';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { FleetScreen } from './FleetScreen';
import type { FleetPrinter } from '../api/fleet';
import type { MaintenanceStatusRow } from '../api/maintenance';
import * as printersApi from '../api/printers';
import { mkPlugin, mkSpool, pluginsBody } from '../test/inventoryFixtures';
import { resetPluginStore } from '../api/plugins';

// ── Mock WebSocket ──────────────────────────────────────────────────────────
class MockWS {
  static instances: MockWS[] = [];
  onmessage: ((e: { data: string }) => void) | null = null;
  close = vi.fn();
  constructor() {
    MockWS.instances.push(this);
  }
}

// ── Fixtures ────────────────────────────────────────────────────────────────
const SLICER_VERSIONS = {
  providers: [{ provider_id: 'laminus', supported: true, default: '2.5.1', versions: ['2.5.1', '2.2.0'], error: null }],
  pinned: [],
};
const PRINTER_1 = fleetPrinter({
  id: asPrinterId(1),
  name: 'Forge',
  printer_type: 'elegoo_centauri',
  plugin_id: 'elegoo_centauri',
  enabled: true,
  queue_on: true,
  connected: true,
  awaiting_plate_clear: false,
  no_snapshots_while_idle: false,
  loaded_filaments: [{ slot: 0, filament_id: null, name: 'Bambu PA-CF', type: 'PA-CF', color: '#0c0c0c' }],
  state: 'RUNNING',
  progress: 28,
  remaining_time: 312,
  layer_num: 88,
  total_layers: 312,
  temperatures: { nozzle: 285, bed: 95, chamber: 58 },
  capabilities: {},
  current_print: 'arm_bracket.gcode',
  fan_model: 0,
  fan_aux: 0,
  fan_box: 0,
});

const PRINTER_CONTROLS = fleetPrinter({
  id: asPrinterId(1),
  name: 'Forge',
  printer_type: 'elegoo_centauri',
  plugin_id: 'elegoo_centauri',
  enabled: true,
  queue_on: true,
  connected: true,
  awaiting_plate_clear: false,
  no_snapshots_while_idle: false,
  loaded_filaments: [{ slot: 0, filament_id: null, name: 'PA-CF', type: 'PA-CF', color: '#0c0c0c' }],
  state: 'RUNNING',
  progress: 28,
  remaining_time: 312,
  layer_num: 88,
  total_layers: 312,
  temperatures: { nozzle: 285, bed: 95, chamber: 58 },
  capabilities: {
    pause_resume: true,
    chamber_light: true,
    fan_control: true,
    temp_control: true,
  },
  current_print: 'arm_bracket.gcode',
  fan_model: 80,
  fan_aux: 60,
  fan_box: 40,
});

const NOT_HELD = { can_hold: false, overdue: 'due now', held: false, hold_reason: null, snoozed_until: null };

function mockFetch(data: FleetPrinter[], maintenanceRows: MaintenanceStatusRow[] = []) {
  vi.stubGlobal('fetch', vi.fn((url: string) => {
    if (url === '/api/v1/maintenance/status') {
      return Promise.resolve(jsonResponse(maintenanceRows));
    }
    return Promise.resolve(jsonResponse(data));
  }));
}

describe('FleetScreen', () => {
  beforeEach(() => {
    MockWS.instances = [];
    vi.stubGlobal('WebSocket', MockWS);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  describe('card media toggle (camera / image)', () => {
    const imgSrcs = (c: HTMLElement) => Array.from(c.querySelectorAll('img')).map(i => i.getAttribute('src') ?? '');

    beforeEach(() => { localStorage.clear(); });
    afterEach(() => { localStorage.clear(); });

    it('defaults to the camera and switches every card to the plugin-served image, persisting the choice', async () => {
      mockFetch([PRINTER_1]);
      const { container, unmount } = render(<FleetScreen />);
      await waitFor(() => expect(screen.getByText('Forge')).toBeInTheDocument());
      expect(screen.queryByTestId('printer-image')).toBeNull();
      expect(imgSrcs(container).some(src => src.includes('/snapshot'))).toBe(true);   // anchors the no-camera check below

      fireEvent.click(screen.getByRole('button', { name: 'Image' }));
      expect(await screen.findByTestId('printer-image')).toBeInTheDocument();
      expect(imgSrcs(container).some(src => src.includes('/printers/1/image'))).toBe(true);
      expect(imgSrcs(container).some(src => src.includes('/snapshot'))).toBe(false);   // no camera requests in image mode
      expect(localStorage.getItem('themis.fleet.media')).toBe('image');

      unmount();                                                       // a reload remembers it
      mockFetch([PRINTER_1]);
      render(<FleetScreen />);
      expect(await screen.findByTestId('printer-image')).toBeInTheDocument();

      fireEvent.click(screen.getByRole('button', { name: 'Camera' }));
      await waitFor(() => expect(screen.queryByTestId('printer-image')).toBeNull());
      expect(localStorage.getItem('themis.fleet.media')).toBe('camera');
    });

    it('plays the animation only on the printer that is printing', async () => {
      localStorage.setItem('themis.fleet.media', 'image');
      mockFetch([PRINTER_1, { ...PRINTER_1, id: asPrinterId(2), name: 'Anvil', state: 'PAUSE' },
                 { ...PRINTER_1, id: asPrinterId(3), name: 'Bellows', state: 'IDLE' }]);
      const { container } = render(<FleetScreen />);
      await screen.findByText('Bellows');
      expect(imgSrcs(container)).toEqual([
        '/api/v1/printers/1/image?animated=true', '/api/v1/printers/2/image', '/api/v1/printers/3/image',
      ]);
    });

    it('shows the picture on collapsed rows whatever the card setting, and the model badge when there is none', async () => {
      localStorage.setItem('themis.fleet.media', 'camera');
      mockFetch([PRINTER_1, { ...PRINTER_1, id: asPrinterId(2), name: 'Anvil', state: 'PAUSE' }]);
      const { container } = render(<FleetScreen />);
      fireEvent.click(await screen.findByTitle('Rows'));
      await waitFor(() => expect(imgSrcs(container)).toEqual(['/api/v1/printers/1/image?animated=true', '/api/v1/printers/2/image']));

      const thumb = screen.getAllByTestId('printer-thumb')[0]!;
      expect(thumb.textContent).toBe('');
      fireEvent.error(thumb.querySelector('img')!);
      expect(thumb.querySelector('img')).toBeNull();
      expect(thumb.textContent).not.toBe('');
    });

    it('falls back to a generic printer icon when the plugin has no picture', async () => {
      localStorage.setItem('themis.fleet.media', 'image');
      mockFetch([PRINTER_1]);
      const { container } = render(<FleetScreen />);
      await screen.findByTestId('printer-image');
      fireEvent.error(container.querySelector('[data-testid="printer-image"] img')!);
      expect(await screen.findByTestId('printer-image-fallback')).toBeInTheDocument();
      expect(container.querySelector('[data-testid="printer-image"] img')).toBeNull();
    });
  });

  it('shows printer name loaded from API', async () => {
    mockFetch([PRINTER_1]);
    render(<FleetScreen />);
    await waitFor(() => expect(screen.getByText('Forge')).toBeInTheDocument());
  });

  it('uses snapshots in the grid and streams the camera when the printer is expanded', async () => {
    mockFetch([{ ...PRINTER_1, capabilities: { camera: true } }]);
    const { container } = render(<FleetScreen />);
    const name = await screen.findByText('Forge');
    expect(container.querySelector('img[src*="/printers/1/snapshot"]')).toBeInTheDocument();
    fireEvent.click(name);
    expect(container.querySelector('img[src*="/printers/1/camera"]')).toBeInTheDocument();
    expect(container.querySelector('img[src*="/printers/1/snapshot"]')).toBeNull();
    fireEvent.click(screen.getByTitle('Collapse'));
    expect(container.querySelector('img[src*="/printers/1/snapshot"]')).toBeInTheDocument();
  });

  it('shows correct printer count in header', async () => {
    mockFetch([PRINTER_1]);
    render(<FleetScreen />);
    await waitFor(() => expect(screen.getByText(/^1 printer$/i)).toBeInTheDocument());
  });

  it('shows 0 printers when API returns empty list', async () => {
    mockFetch([]);
    render(<FleetScreen />);
    await waitFor(() => expect(screen.getByText(/0 printers/i)).toBeInTheDocument());
  });

  it('applies a WebSocket printer_state update to the matching printer', async () => {
    mockFetch([PRINTER_1]);
    render(<FleetScreen />);
    await waitFor(() => expect(screen.getByText('Forge')).toBeInTheDocument());

    act(() => {
      MockWS.instances[0]!.onmessage?.({
        data: JSON.stringify({ type: 'printer_state', data: { ...PRINTER_1, name: 'Forge II' } }),
      });
    });

    expect(screen.getByText('Forge II')).toBeInTheDocument();
    expect(screen.queryByText('Forge')).toBeNull();                     // replaced in place, not duplicated
    expect(screen.getByText(/1 printers?/i)).toBeInTheDocument();
  });

  it('ignores WebSocket events that are not printer_state, even if they carry printer-shaped data', async () => {
    mockFetch([PRINTER_1]);
    render(<FleetScreen />);
    await waitFor(() => expect(screen.getByText('Forge')).toBeInTheDocument());

    act(() => {
      MockWS.instances[0]!.onmessage?.({
        data: JSON.stringify({ type: 'plate_clear_required', data: { ...PRINTER_1, name: 'Hijacked' } }),
      });
    });

    expect(screen.getByText('Forge')).toBeInTheDocument();
    expect(screen.queryByText('Hijacked')).toBeNull();
    expect(screen.getByText(/1 printers?/i)).toBeInTheDocument();       // and it did not add a printer either
  });

  it('a printer whose setup is incomplete carries the setup badge and card; a live printer_configured event clears both (BIZ-369)', async () => {
    mockFetch([{ ...PRINTER_1, configured: false, config_error: 'Missing Access Code' }, { ...PRINTER_1, id: asPrinterId(2), name: 'Held', queue_on: false }]);
    render(<FleetScreen />);
    await waitFor(() => expect(screen.getByText('Forge')).toBeInTheDocument());
    expect(screen.getAllByTestId('setup-badge')).toHaveLength(1);
    expect(screen.getAllByTestId('queue-off-badge')).toHaveLength(1);
    expect(screen.getByTestId('setup-card').textContent).toMatch(/Missing Access Code/);

    act(() => {
      MockWS.instances[0]!.onmessage?.({
        data: JSON.stringify({ type: 'printer_configured', data: { printer_id: 1, configured: true, config_error: null } }),
      });
    });
    expect(screen.queryByTestId('setup-badge')).toBeNull();
    expect(screen.queryByTestId('setup-card')).toBeNull();
    expect(screen.getAllByTestId('queue-off-badge')).toHaveLength(1);
  });

  it('shows an alarm badge linking to that printer\'s alarms, only while it has unacknowledged alarms', async () => {
    mockFetch([{ ...PRINTER_1, alarm_count: 2, alarm_severity: 'error' }]);
    render(<FleetScreen />);
    const badge = await screen.findByTestId('alarm-badge');
    expect(badge.textContent).toContain('2');
    expect(badge.getAttribute('href')).toBe('/alarms?printer=1');
    expect(badge.getAttribute('title')).toBe('2 active alarms (worst: error)');
  });

  it('shows no alarm badge for a printer without alarms, and keeps the badge across a telemetry-only update', async () => {
    mockFetch([{ ...PRINTER_1, alarm_count: 1, alarm_severity: 'fatal' }, { ...PRINTER_1, id: asPrinterId(2), name: 'Calm', alarm_count: 0, alarm_severity: null }]);
    render(<FleetScreen />);
    await screen.findByText('Calm');
    expect(screen.getAllByTestId('alarm-badge')).toHaveLength(1);

    act(() => {                                                       // a websocket frame has no alarm fields
      MockWS.instances[0]!.onmessage?.({ data: JSON.stringify({ type: 'printer_state', data: { id: 1, state: 'IDLE' } }) });
    });
    expect(screen.getAllByTestId('alarm-badge')).toHaveLength(1);
  });

  it('closes WebSocket on unmount', async () => {
    mockFetch([PRINTER_1]);
    const { unmount } = render(<FleetScreen />);
    await waitFor(() => expect(MockWS.instances.length).toBe(1));
    unmount();
    expect(MockWS.instances[0]!.close).toHaveBeenCalled();
  });

  it('clicking Pause calls pausePrinter with printer id', async () => {
    const spy = vi.spyOn(printersApi, 'pausePrinter').mockResolvedValue(undefined);
    mockFetch([PRINTER_CONTROLS]);
    render(<FleetScreen />);
    fireEvent.click(await screen.findByText('Forge'));
    fireEvent.click(await screen.findByText('Pause'));
    expect(spy).toHaveBeenCalledWith(String(PRINTER_CONTROLS.id));
    spy.mockRestore();
  });

  it('offers Skip objects on a running print only when the printer can skip objects, and opens the picker (BIZ-396)', async () => {
    const spy = vi.spyOn(printersApi, 'getPrintObjects').mockResolvedValue({ job_id: null, bed: null, objects: [] });
    mockFetch([PRINTER_CONTROLS]);
    const { unmount } = render(<FleetScreen />);
    fireEvent.click(await screen.findByText('Forge'));
    await screen.findByText('Pause');
    expect(screen.queryByRole('button', { name: 'Skip objects' })).toBeNull();
    unmount();

    mockFetch([{ ...PRINTER_CONTROLS, capabilities: { ...PRINTER_CONTROLS.capabilities, skip_objects: true } }]);
    render(<FleetScreen />);
    fireEvent.click(await screen.findByText('Forge'));
    fireEvent.click(await screen.findByRole('button', { name: 'Skip objects' }));
    expect(await screen.findByRole('dialog', { name: 'Skip objects' })).toBeTruthy();
    expect(spy).toHaveBeenCalledWith(1);
    spy.mockRestore();
  });

  it('details list every tool of a tool changer with its own temperature, and real targets', async () => {
    const u1: FleetPrinter = {
      ...PRINTER_CONTROLS, name: 'Shuna', printer_type: 'snapmaker_extended',
      temperatures: {
        nozzle: 220, nozzle_target: 220, bed: 55, bed_target: 55,
        extruders: [0, 1, 2, 3].map(i => ({ index: i, temp: i === 2 ? 220 : 32, target: i === 2 ? 220 : 0 })),
      },
    };
    mockFetch([u1]);
    render(<FleetScreen />);
    fireEvent.click(await screen.findByText('Shuna'));
    for (const t of ['T0', 'T1', 'T2', 'T3']) expect(await screen.findByText(`Nozzle ${t}`)).toBeInTheDocument();
    expect(screen.getAllByText('/ 220°C')).toHaveLength(1);        // only the heated tool has a target
    expect(screen.getByText('/ 55°C')).toBeInTheDocument();         // bed target is the printer's, not a fixed 60
    expect(screen.queryByText(/^Nozzle$/)).toBeNull();
  });

  it('clicking Stop calls stopPrinter', async () => {
    const spy = vi.spyOn(printersApi, 'stopPrinter').mockResolvedValue(undefined);
    mockFetch([PRINTER_CONTROLS]);
    render(<FleetScreen />);
    fireEvent.click(await screen.findByText('Forge'));
    fireEvent.click(await screen.findByText('Stop'));
    expect(spy).toHaveBeenCalledWith(String(PRINTER_CONTROLS.id));
    spy.mockRestore();
  });

  it('shows the due-maintenance hat with a tooltip on the matching printer card', async () => {
    mockFetch([PRINTER_1], [
      { printer_id: PRINTER_1.id, printer_name: PRINTER_1.name, item_id: 1, item_name: 'Wash plate', due: true, last_done_at: '2026-01-01T00:00:00', ...NOT_HELD },
    ]);
    render(<FleetScreen />);
    await waitFor(() => expect(screen.getByText('Forge')).toBeInTheDocument());
    await waitFor(() => expect(screen.getByTitle('Wash plate')).toBeInTheDocument());
    expect(screen.queryByText(/1 due/i)).toBeNull(); // the old count-pill badge no longer renders
  });

  it('adds a maintenance item from the expanded printer card', async () => {
    mockFetch([PRINTER_1]);
    render(<FleetScreen />);
    fireEvent.click(await screen.findByText('Forge')); // expand the card

    fireEvent.click(await screen.findByTitle('Add maintenance item'));
    fireEvent.change(screen.getByPlaceholderText('Maintenance item name'), { target: { value: 'Check belts' } });
    fireEvent.click(screen.getByRole('button', { name: /^save$/i }));

    await waitFor(() => expect(
      (fetch as unknown as ReturnType<typeof vi.fn>).mock.calls.some(
        (c: unknown[]) => c[0] === '/api/v1/maintenance/items' && (c[1] as RequestInit)?.method === 'POST'
      )
    ).toBe(true));
  });

  it('pre-fills the quick-add modal with the printer\'s own resolved vendor/model', async () => {
    vi.stubGlobal('fetch', vi.fn((url: string) => {
      if (url === '/api/v1/fleet') {
        return Promise.resolve(jsonResponse([PRINTER_1]));
      }
      if (url === '/api/v1/maintenance/status') {
        return Promise.resolve(jsonResponse([]));
      }
      if (url.includes('orca-machine-catalog')) {
        return Promise.resolve(jsonResponse([
            { name: 'Elegoo Centauri Carbon 0.4 nozzle', vendor: 'Elegoo', printer_model: 'Centauri Carbon', nozzle: '0.4', source: 'system' },
          ]));
      }
      // Plural fleet-printers list (GET /api/v1/printers) — feeds useFleetVendorModels(),
      // which populates the form's own vendor/model dropdown options. This is a
      // SEPARATE call from the singular per-printer fetch below (used directly by
      // the modal to resolve THIS printer's pre-fill) — both must be stubbed with
      // real machine_profile data, or the dropdown has no options
      // even once pre-fill resolves.
      if (url === '/api/v1/printers') {
        return Promise.resolve(jsonResponse([
            { id: PRINTER_1.id, machine_profile: 'Elegoo Centauri Carbon 0.4 nozzle' },
          ]));
      }
      // Individual printer fetch (GET /api/v1/printers/:id) — includes the field
      // resolveVendorModelForProfile needs, unlike the blanket mockFetch() helper
      // used by the sibling test above (which can't exercise this pre-fill path).
      if (url.match(/\/api\/v1\/printers\/\d+$/)) {
        return Promise.resolve(jsonResponse({
            id: PRINTER_1.id, name: PRINTER_1.name, printer_type: PRINTER_1.printer_type,
            enabled: true, no_snapshots_while_idle: false,
            machine_profile: 'Elegoo Centauri Carbon 0.4 nozzle',
            orca_printer_profiles: [], connection_config: {},
            loaded_filaments: [],
          }));
      }
      return Promise.resolve(jsonResponse({}));
    }));

    render(<FleetScreen />);
    fireEvent.click(await screen.findByText('Forge')); // expand the card
    fireEvent.click(await screen.findByTitle('Add maintenance item'));

    // "Model-specific" becomes checked and the vendor/model resolve automatically,
    // proving the pre-fill actually ran (not just that the form renders blank).
    await waitFor(() => expect((screen.getByLabelText<HTMLInputElement>(/model-specific/i)).checked).toBe(true));
    await waitFor(() => expect(screen.getByRole('option', { name: 'Elegoo', selected: true } as never)).toBeInTheDocument());
  });

  it('lists due maintenance items in the expanded card and acknowledges one', async () => {
    mockFetch([PRINTER_1], [
      { printer_id: PRINTER_1.id, printer_name: PRINTER_1.name, item_id: 1, item_name: 'Wash plate', due: true, last_done_at: '2026-01-01T00:00:00', ...NOT_HELD },
    ]);
    render(<FleetScreen />);
    fireEvent.click(await screen.findByText('Forge')); // expand the card

    expect(await screen.findByText('Wash plate')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /mark done/i }));
    fireEvent.change(screen.getByLabelText('Maintenance note'), { target: { value: 'new sheet' } });
    fireEvent.click(screen.getByRole('button', { name: /^save$/i }));

    await waitFor(() => expect(
      (fetch as unknown as ReturnType<typeof vi.fn>).mock.calls.some(
        (c: unknown[]) => typeof c[0] === 'string' && (c[0]) === `/api/v1/maintenance/printers/${PRINTER_1.id}/items/1/complete`
          && (c[1] as RequestInit)?.method === 'POST' && jsonBodyOf<{ note?: string }>(c[1] as RequestInit).note === 'new sheet'
      )
    ).toBe(true));
  });

  it('shows a hold Themis placed and resumes it in one click (BIZ-414)', async () => {
    mockFetch([{ ...PRINTER_1, state: 'IDLE', hold_kind: 'alarm', holds: ['Error: Nozzle clog'] }]);
    render(<FleetScreen />);
    expect(await screen.findByTestId('hold-badge')).toHaveTextContent('Held: Error: Nozzle clog');
    fireEvent.click(screen.getAllByRole('button', { name: /resume/i })[0]!);
    await waitFor(() => expect(
      (fetch as unknown as ReturnType<typeof vi.fn>).mock.calls.some(
        (c: unknown[]) => c[0] === `/api/v1/printers/${PRINTER_1.id}/resume-hold` && (c[1] as RequestInit)?.method === 'POST')
    ).toBe(true));
  });

  it('offers no Resume without a hold of Themis\' own (BIZ-414)', async () => {
    mockFetch([{ ...PRINTER_1, state: 'IDLE', hold_kind: null, holds: ['Maintenance overdue: Wash plate (due now)'] }]);
    render(<FleetScreen />);
    expect(await screen.findByTestId('hold-badge')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^.?resume$/i })).toBeNull();
  });

  it('shows a maintenance hold and snoozes it (BIZ-413)', async () => {
    mockFetch([PRINTER_1], [
      { printer_id: PRINTER_1.id, printer_name: PRINTER_1.name, item_id: 1, item_name: 'Wash plate', due: true,
        last_done_at: '2026-01-01T00:00:00', can_hold: true, overdue: '3 jobs past due', held: true,
        hold_reason: 'Maintenance overdue: Wash plate (3 jobs past due)', snoozed_until: null },
    ]);
    render(<FleetScreen />);
    fireEvent.click(await screen.findByText('Forge'));
    expect(await screen.findByText('Holding queue')).toBeInTheDocument();
    expect(screen.getByText(/3 jobs past due/)).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Snooze Wash plate'), { target: { value: '4' } });
    await waitFor(() => expect(
      (fetch as unknown as ReturnType<typeof vi.fn>).mock.calls.some(
        (c: unknown[]) => c[0] === `/api/v1/maintenance/printers/${PRINTER_1.id}/items/1/snooze`
          && jsonBodyOf<{ hours: number }>(c[1] as RequestInit).hours === 4)
    ).toBe(true));
  });

});

// ── Integration: FilamentPicker + SlotSpoolPicker spool selection ─────────────

import userEvent from '@testing-library/user-event';
import { jsonResponse } from '../test/fetchStub';
import { jsonBodyOf } from '../test/requestBody';
import { asPrinterId } from '../api/ids';

const SPOOL_INTEGRATION = fleetPrinter({
  id: asPrinterId(2),
  name: 'Atlas',
  printer_type: 'elegoo_centauri',
  plugin_id: 'elegoo_centauri',
  enabled: true,
  queue_on: true,
  connected: true,
  awaiting_plate_clear: false,
  no_snapshots_while_idle: false,
  loaded_filaments: [{ slot: 0, filament_id: null, name: 'Slot 1', type: '', color: '', spoolman_spool_id: null }],
  state: 'IDLE',
  progress: 0,
  remaining_time: 0,
  layer_num: null,
  total_layers: null,
  temperatures: { nozzle: 25, bed: 25 },
  capabilities: {},
  current_print: null,
  fan_model: 0,
  fan_aux: 0,
  fan_box: 0,
});

const MOCK_SPOOL = mkSpool('3', {
  remaining_g: 500,
  material: { vendor: 'ELEGOO', name: 'Space Grey PLA', material: 'PLA', color_hex: '#AAAAAA' },
});

const MOCK_API_PRINTER = {
  id: 2, name: 'Atlas', printer_type: 'elegoo_centauri', enabled: true,
  queue_on: false, awaiting_plate_clear: false, no_snapshots_while_idle: false, connected: true,
  machine_profile_override: null,
  orca_printer_profiles: [],
  connection_config: { host: '10.0.0.1' },
  loaded_filaments: [{ slot: 0, filament_id: null, name: 'Slot 1', type: '', color: '', filament_profile: null, spoolman_spool_id: null }],
};

function makeIntegrationFetch(
  capturedCalls: Array<[string, RequestInit | undefined]>,
) {
  return vi.fn((url: string, init?: RequestInit) => {
    capturedCalls.push([url, init]);
    // Fleet list
    if (url === '/api/v1/fleet') {
      return Promise.resolve(jsonResponse([SPOOL_INTEGRATION]));
    }
    // The active inventory provider, its spools and materials
    if (url === '/api/v1/plugins') {
      return Promise.resolve(jsonResponse(pluginsBody(mkPlugin({ id: 'spoolman' }))));
    }
    if (url === '/api/v1/inventory/spools') {
      return Promise.resolve(jsonResponse({ provider: 'spoolman', stale: false, as_of: '2026-01-01T00:00:00Z', items: [MOCK_SPOOL] }));
    }
    if (url === '/api/v1/inventory/materials') {
      return Promise.resolve(jsonResponse({ provider: 'spoolman', stale: false, as_of: '2026-01-01T00:00:00Z', items: [] }));
    }
    // Printer types
    if (url.includes('/api/v1/printers/types')) {
      return Promise.resolve(jsonResponse([]));
    }
    // Machine catalog
    if (url.includes('orca-machine-catalog')) {
      return Promise.resolve(jsonResponse([]));
    }
    // Printer profiles
    if (url.match(/\/api\/v1\/printers\/\d+\/profiles/)) {
      return Promise.resolve(jsonResponse({ print_profiles: [], filament_profiles: [] }));
    }
    // Individual printer fetch
    if (url.match(/\/api\/v1\/printers\/\d+/) && !init?.method) {
      return Promise.resolve(jsonResponse(MOCK_API_PRINTER));
    }
    // PATCH save
    if (url.match(/\/api\/v1\/printers\/\d+/) && init?.method === 'PATCH') {
      return Promise.resolve(jsonResponse(MOCK_API_PRINTER));
    }
    return Promise.resolve(jsonResponse({}));
  });
}

describe('FleetScreen FilamentPicker + SlotSpoolPicker integration', () => {
  let calls: Array<[string, RequestInit | undefined]>;

  beforeEach(() => {
    resetPluginStore();
    calls = [];
    MockWS.instances = [];
    vi.stubGlobal('WebSocket', MockWS);
    vi.stubGlobal('fetch', makeIntegrationFetch(calls));
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('saves correct spool fields when a spool is selected in FilamentPicker', async () => {
    const user = userEvent.setup();
    render(<FleetScreen />);

    // Wait for the printer tile to appear and click to expand it
    fireEvent.click(await screen.findByText('Atlas'));

    // Click the "Change" button to open FilamentPicker
    const changeBtn = await screen.findByRole('button', { name: /change/i });
    await user.click(changeBtn);

    // Wait for the spool combobox to appear (FilamentPicker fetches printer data)
    const searchInput = await screen.findByPlaceholderText(/^Search spools/);
    expect(screen.getByRole('button', { name: 'Scan a spool label' })).toBeTruthy();    // the provider can decode labels

    // Focus to open dropdown, then pick the spool via mouseDown
    fireEvent.focus(searchInput);
    const spoolOption = await screen.findByText(/#3 ELEGOO Space Grey PLA PLA/);
    fireEvent.mouseDown(spoolOption);

    // Click "Save filaments"
    await user.click(screen.getByRole('button', { name: /save filaments/i }));

    // Verify the PATCH call contains the correct spool fields
    const patchCall = calls.find(([url, init]) => url.match(/\/api\/v1\/printers\/\d+/) && init?.method === 'PATCH');
    expect(patchCall).toBeTruthy();
    const body = jsonBodyOf<{ loaded_filaments: { inventory: unknown; type: string; color: string }[] }>(patchCall![1]);
    const slot = body.loaded_filaments[0]!;
    expect(slot.inventory).toEqual({ provider: 'spoolman', spool_ref: '3' });
    expect(slot.type).toBe('PLA');
    expect(slot.color).toBe('#AAAAAA');
  });
});

describe('FleetScreen — edit printer machine rate', () => {
  afterEach(() => { vi.unstubAllGlobals(); });

  async function openEdit(printerFetch: (url: string) => Promise<unknown>) {
    const calls: Array<[string, RequestInit | undefined]> = [];
    vi.stubGlobal('WebSocket', MockWS);
    vi.stubGlobal('fetch', vi.fn((url: string, init?: RequestInit) => {
      calls.push([url, init]);
      if (url === '/api/v1/fleet') return Promise.resolve(jsonResponse([SPOOL_INTEGRATION]));
      if (/\/api\/v1\/printers\/\d+$/.test(url) && !init?.method) return printerFetch(url);
      if (url === '/api/v1/slicer/versions') return Promise.resolve(jsonResponse(SLICER_VERSIONS));
      return Promise.resolve(jsonResponse(url.includes('types') || url.includes('catalog') ? [] : {}));
    }));
    render(<FleetScreen />);
    fireEvent.click(await screen.findByText('Atlas'));
    fireEvent.click(await screen.findByTitle('Edit printer'));
    return calls;
  }

  it('keeps Save disabled when the printer failed to load, so a blank form cannot wipe the machine rate', async () => {
    const calls = await openEdit(() => Promise.reject(new Error('boom')));
    vi.spyOn(console, 'error').mockImplementation(() => {});
    const save = await screen.findByRole<HTMLButtonElement>('button', { name: /save changes/i });
    await waitFor(() => expect(calls.some(([u]) => /printers\/2$/.test(u))).toBe(true));
    expect(save.disabled).toBe(true);
    fireEvent.click(save);
    expect(calls.some(([, i]) => i?.method === 'PATCH')).toBe(false);
  });

  it('enables Save once loaded and sends the stored machine rate back unchanged', async () => {
    const calls = await openEdit(() => Promise.resolve(jsonResponse({ ...MOCK_API_PRINTER, machine_rate_per_hour: 4.5 })));
    const save = await screen.findByRole<HTMLButtonElement>('button', { name: /save changes/i });
    await waitFor(() => expect(save.disabled).toBe(false));
    fireEvent.click(save);
    await waitFor(() => expect(calls.some(([, i]) => i?.method === 'PATCH')).toBe(true));
    const body = jsonBodyOf(calls.find(([, i]) => i?.method === 'PATCH')![1]);
    expect(body.machine_rate_per_hour).toBe(4.5);
  });

  it('round-trips the heat-up watts and power circuit (BIZ-412), blank meaning the default', async () => {
    const calls = await openEdit(() => Promise.resolve(jsonResponse({ ...MOCK_API_PRINTER, heat_watts: 800, power_circuit: 'garage' })));
    const save = await screen.findByRole<HTMLButtonElement>('button', { name: /save changes/i });
    await waitFor(() => expect(save.disabled).toBe(false));
    expect(screen.getByLabelText<HTMLInputElement>('Heat-up draw (watts)').value).toBe('800');
    fireEvent.change(screen.getByLabelText('Power circuit'), { target: { value: '  ' } });
    fireEvent.change(screen.getByLabelText('Heat-up draw (watts)'), { target: { value: '1200' } });
    fireEvent.click(save);
    await waitFor(() => expect(calls.some(([, i]) => i?.method === 'PATCH')).toBe(true));
    const body = jsonBodyOf(calls.find(([, i]) => i?.method === 'PATCH')![1]);
    expect([body.heat_watts, body.power_circuit]).toEqual([1200, null]);
  });

  it('pins the slicer version from the installed releases and unpins with Default (BIZ-416)', async () => {
    const calls = await openEdit(() => Promise.resolve(jsonResponse({ ...MOCK_API_PRINTER, pinned_slicer_version: '1.9.0' })));
    const save = await screen.findByRole<HTMLButtonElement>('button', { name: /save changes/i });
    await waitFor(() => expect(save.disabled).toBe(false));
    const select = screen.getByLabelText<HTMLSelectElement>('Slicer version');
    expect(select.value).toBe('1.9.0');
    await screen.findByRole('option', { name: '2.2.0' });
    expect(screen.getByRole('option', { name: '1.9.0 (not installed)' })).toBeTruthy();   // a pin the sidecar dropped
    expect(screen.getByRole('option', { name: 'Default (2.5.1)' })).toBeTruthy();
    fireEvent.change(select, { target: { value: '2.2.0' } });
    fireEvent.click(save);
    await waitFor(() => expect(calls.some(([, i]) => i?.method === 'PATCH')).toBe(true));
    expect(jsonBodyOf(calls.find(([, i]) => i?.method === 'PATCH')![1]).pinned_slicer_version).toBe('2.2.0');
  });

  it('sends null when the pin is set back to Default (BIZ-416)', async () => {
    const calls = await openEdit(() => Promise.resolve(jsonResponse({ ...MOCK_API_PRINTER, pinned_slicer_version: '2.2.0' })));
    const save = await screen.findByRole<HTMLButtonElement>('button', { name: /save changes/i });
    await waitFor(() => expect(save.disabled).toBe(false));
    fireEvent.change(screen.getByLabelText('Slicer version'), { target: { value: '' } });
    fireEvent.click(save);
    await waitFor(() => expect(calls.some(([, i]) => i?.method === 'PATCH')).toBe(true));
    expect(jsonBodyOf(calls.find(([, i]) => i?.method === 'PATCH')![1]).pinned_slicer_version).toBeNull();
  });
});

// ── Ready-for-work gate + reconnect (fetch-level: asserts the real request and the resulting UI) ───
describe('FleetScreen — ready-for-work gate and reconnect', () => {
  const AWAITING: FleetPrinter = { ...PRINTER_1, state: 'IDLE', progress: 0, remaining_time: 0, current_print: null, awaiting_plate_clear: true, idle: true };
  const OFFLINE: FleetPrinter = { ...PRINTER_1, connected: false, state: 'unknown', progress: 0, remaining_time: 0, current_print: null };

  type Call = { url: string; method: string };

  /** Fleet endpoint serves `printer()` (re-evaluated per GET so tests can change it); POSTs go to `post`. */
  function stubFleetApi(printer: () => FleetPrinter, post: (url: string) => boolean = () => true): Call[] {
    const calls: Call[] = [];
    vi.stubGlobal('fetch', vi.fn((url: string, init?: RequestInit) => {
      const method = init?.method ?? 'GET';
      calls.push({ url, method });
      if (method === 'POST') {
        const ok = post(url);
        return Promise.resolve(ok ? jsonResponse({ ok }) : new Response('unavailable', { status: 503 }));
      }
      if (url === '/api/v1/maintenance/status') return Promise.resolve(jsonResponse([]));
      return Promise.resolve(jsonResponse([printer()]));
    }));
    return calls;
  }
  const fleetGets = (calls: Call[]) => calls.filter(c => c.url === '/api/v1/fleet' && c.method === 'GET').length;

  beforeEach(() => {
    MockWS.instances = [];
    vi.stubGlobal('WebSocket', MockWS);
  });
  afterEach(() => vi.unstubAllGlobals());

  it('offers "Ready for new work" only while the printer is awaiting plate clear', async () => {
    stubFleetApi(() => PRINTER_1);
    render(<FleetScreen />);
    fireEvent.click(await screen.findByText('Forge'));
    await screen.findByText(/capable:/i); // expanded card header is rendered
    expect(screen.queryByRole('button', { name: /ready for new work/i })).toBeNull();
  });

  it('says why a paused print stopped, and does not offer "Ready for new work" while it is on the bed', async () => {
    let p: FleetPrinter = { ...PRINTER_1, state: 'PAUSE', awaiting_plate_clear: true, status_reason: 'T0: Detect filament tangled!' };
    stubFleetApi(() => p);
    const { unmount } = render(<FleetScreen />);
    expect((await screen.findByTestId('status-reason')).textContent).toBe('Paused: T0: Detect filament tangled!');
    expect(screen.queryByRole('button', { name: /ready for new work/i })).toBeNull();
    fireEvent.click(screen.getByText('Forge'));
    await screen.findByText(/capable:/i);
    expect(screen.queryByRole('button', { name: /ready for new work/i })).toBeNull();
    unmount();
    p = { ...p, status_reason: null };
    render(<FleetScreen />);
    expect((await screen.findByTestId('status-reason')).textContent).toBe('Paused: No reason available. Check the printer\'s screen.');
  });

  it('keeps "Ready for new work" off a running print, and shows an error\'s reason with it on', async () => {
    let p: FleetPrinter = { ...PRINTER_1, state: 'RUNNING', awaiting_plate_clear: true };
    stubFleetApi(() => p);
    const { unmount } = render(<FleetScreen />);
    await screen.findByText('Forge');
    expect(screen.queryByRole('button', { name: /ready for new work/i })).toBeNull();
    expect(screen.queryByTestId('status-reason')).toBeNull();
    unmount();
    p = { ...AWAITING, state: 'FAILED', status_reason: 'Move out of range' };
    render(<FleetScreen />);
    expect((await screen.findByTestId('status-reason')).textContent).toBe('Error: Move out of range');
    expect(screen.getByRole('button', { name: /ready for new work/i })).toBeInTheDocument();
  });

  it('shows the reason on a row and on the expanded card too, with no ready button on the row', async () => {
    stubFleetApi(() => ({ ...AWAITING, state: 'PAUSE', idle: false, progress: 40, status_reason: 'T0: Tangle' }));
    render(<FleetScreen />);
    fireEvent.click(await screen.findByTitle('Rows'));
    expect((await screen.findByTestId('status-reason')).textContent).toBe('Paused: T0: Tangle');
    expect(screen.getByText('40%')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /ready for new work/i })).toBeNull();
    fireEvent.click(screen.getAllByText('Forge')[0]!);
    await screen.findByText(/capable:/i);
    expect(screen.getAllByTestId('status-reason')).toHaveLength(2);
  });

  it('does not offer "Ready for new work" on a connected printer that is busy in some other state', async () => {
    stubFleetApi(() => ({ ...AWAITING, state: 'UNKNOWN', idle: false }));
    render(<FleetScreen />);
    await screen.findByText('Forge');
    expect(screen.queryByRole('button', { name: /ready for new work/i })).toBeNull();
  });

  it('flags a printer that collected waived parts, and says when it stopped taking work (BIZ-365)', async () => {
    let p: FleetPrinter = { ...PRINTER_1, waived_parts: 2, waiver_flag: true, waiver_stopped: false };
    stubFleetApi(() => p);
    const { unmount } = render(<FleetScreen />);
    expect((await screen.findAllByTestId('waiver-badge'))[0]!.textContent).toBe('Check: 2 waived');
    unmount();
    p = { ...p, waiver_stopped: true };
    render(<FleetScreen />);
    expect((await screen.findAllByTestId('waiver-badge'))[0]!.textContent).toBe('Stopped: 2 waived');
  });

  it('shows no waiver badge below the thresholds', async () => {
    stubFleetApi(() => ({ ...PRINTER_1, waived_parts: 2, waiver_flag: false, waiver_stopped: false }));
    render(<FleetScreen />);
    await screen.findAllByText('Forge');
    expect(screen.queryByTestId('waiver-badge')).toBeNull();
  });

  it('keeps offering "Ready for new work" after the card is expanded', async () => {
    stubFleetApi(() => AWAITING);
    render(<FleetScreen />);
    await screen.findAllByRole('button', { name: /ready for new work/i });
    fireEvent.click(screen.getByText('Forge'));
    await screen.findByText(/capable:/i);
    expect(screen.getAllByRole('button', { name: /ready for new work/i }).length).toBeGreaterThan(0);
  });

  it('"Ready for new work" POSTs plate-cleared for that printer and disappears once the fleet reports the gate released', async () => {
    let cleared = false;
    const calls = stubFleetApi(
      () => ({ ...AWAITING, awaiting_plate_clear: !cleared }),
      (url) => { if (url.endsWith('/plate-cleared')) cleared = true; return true; },
    );
    render(<FleetScreen />);

    fireEvent.click((await screen.findAllByRole('button', { name: /ready for new work/i }))[0]!);

    await waitFor(() => expect(calls).toContainEqual({ url: '/api/v1/printers/1/plate-cleared', method: 'POST' }));
    await waitFor(() => expect(screen.queryByRole('button', { name: /ready for new work/i })).toBeNull());
  });

  it('"Ready for new work" on a finished project plate clears it at once and leaves the results for later', async () => {
    const posts: unknown[] = [];
    vi.stubGlobal('fetch', vi.fn((url: string, init?: RequestInit) => {
      if (init?.method === 'POST') {
        posts.push({ url, body: JSON.parse(init.body as string) as unknown });
        return Promise.resolve(jsonResponse({ ok: true }));
      }
      if (url === '/api/v1/printers/1/plate-results') return Promise.resolve(jsonResponse(
        { job_id: 5, project_id: 7, parts: [{ project_item_id: 50, file_name: 'Bracket.stl', quantity: 4 }], project_job: true,
          test_print_waiver_id: null, print_failed: false, bed: null, objects: [] }));
      if (url === '/api/v1/maintenance/status') return Promise.resolve(jsonResponse([]));
      return Promise.resolve(jsonResponse([AWAITING]));
    }));
    render(<FleetScreen />);
    fireEvent.click((await screen.findAllByRole('button', { name: /ready for new work/i }))[0]!);
    await waitFor(() => expect(posts).toEqual([{ url: '/api/v1/printers/1/plate-cleared', body: { report_later: true } }]));
    expect(screen.queryByRole('dialog', { name: 'Print results' })).toBeNull();
  });

  it('"Ready for new work" on a waiver test print asks for its results and reports them with the clear (BIZ-365/404)', async () => {
    const posts: { url: string; body: unknown }[] = [];
    let cleared = false;
    vi.stubGlobal('fetch', vi.fn((url: string, init?: RequestInit) => {
      const method = init?.method ?? 'GET';
      if (method === 'POST') {
        posts.push({ url, body: init?.body ? JSON.parse(init.body as string) : null });
        cleared = true;
        return Promise.resolve(jsonResponse({ ok: true, requeued_job_ids: [9], held: [] }));
      }
      if (url === '/api/v1/printers/1/plate-results') return Promise.resolve(jsonResponse(
        { job_id: 5, project_id: 7, parts: [{ project_item_id: 50, file_name: 'Bracket.stl', quantity: 4 }], project_job: true,
          test_print_waiver_id: 3, print_failed: false, bed: { width: 200, depth: 200, origin: { x: 0, y: 0 } },
          objects: [{ label: 'bracket_id_0_copy_0', state: 'ok', skipped: false,
                      footprint: { polygon: [[10, 10], [30, 10], [30, 30], [10, 30]] } }] }));
      if (url === '/api/v1/maintenance/status') return Promise.resolve(jsonResponse([]));
      return Promise.resolve(jsonResponse([{ ...AWAITING, awaiting_plate_clear: !cleared }]));
    }));
    render(<FleetScreen />);
    fireEvent.click((await screen.findAllByRole('button', { name: /ready for new work/i }))[0]!);
    const dialog = await screen.findByRole('dialog', { name: 'Print results' });
    expect(posts).toEqual([]);                                             // nothing is cleared until the results are in
    fireEvent.click(within(dialog).getAllByRole('button').find(b => b.getAttribute('data-label') === 'bracket_id_0_copy_0')!);
    const panel = within(within(dialog).getByRole('group', { name: 'Result for bracket_id_0_copy_0' }));
    fireEvent.click(panel.getByRole('button', { name: 'Failed' }));
    fireEvent.change(panel.getByRole('combobox'), { target: { value: '50' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Clear plate' }));
    await waitFor(() => expect(posts).toEqual([{ url: '/api/v1/printers/1/plate-cleared', body: { job_id: 5, whole_plate_failed: false,
      objects: [{ label: 'bracket_id_0_copy_0', state: 'failed', project_item_id: 50 }], report_later: true, clear_waiver: false } }]));
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Print results' })).toBeNull());
  });

  it('an offline printer offers Reconnect, which POSTs reconnect and refetches the fleet', async () => {
    const calls = stubFleetApi(() => OFFLINE);
    render(<FleetScreen />);
    fireEvent.click(await screen.findByText('Forge'));
    const before = fleetGets(calls);

    fireEvent.click(await screen.findByRole('button', { name: /reconnect/i }));

    await waitFor(() => expect(calls).toContainEqual({ url: '/api/v1/printers/1/reconnect', method: 'POST' }));
    await waitFor(() => expect(fleetGets(calls)).toBeGreaterThan(before));
  });

  it('a failed Reconnect re-enables the button and does not refetch', async () => {
    const calls = stubFleetApi(() => OFFLINE, () => false);
    render(<FleetScreen />);
    fireEvent.click(await screen.findByText('Forge'));
    const before = fleetGets(calls);

    fireEvent.click(await screen.findByRole('button', { name: /reconnect/i }));

    await waitFor(() => expect(calls).toContainEqual({ url: '/api/v1/printers/1/reconnect', method: 'POST' }));
    await waitFor(() => expect((screen.getByRole<HTMLButtonElement>('button', { name: /reconnect/i })).disabled).toBe(false));
    expect(fleetGets(calls)).toBe(before);
  });

  it('a printer that is not offline does not offer Reconnect', async () => {
    stubFleetApi(() => PRINTER_1);
    render(<FleetScreen />);
    fireEvent.click(await screen.findByText('Forge'));
    expect(screen.queryByRole('button', { name: /reconnect/i })).toBeNull();
  });
});

describe('FleetScreen — inventory capability gating', () => {
  afterEach(() => { vi.unstubAllGlobals(); resetPluginStore(); });

  function boot(plugins: ReturnType<typeof mkPlugin>[], slot: string | null) {
    resetPluginStore();
    vi.stubGlobal('WebSocket', MockWS);
    vi.stubGlobal('fetch', vi.fn((url: string) => {
      const reply = (body: unknown) => Promise.resolve(jsonResponse(body));
      if (url === '/api/v1/fleet') return reply([SPOOL_INTEGRATION]);
      if (url === '/api/v1/plugins') return reply({ plugins, selections: { 'inventory.filament': slot } });
      if (url === '/api/v1/inventory/spools') return reply({ provider: 'p', stale: false, as_of: 'x', items: [MOCK_SPOOL] });
      if (url === '/api/v1/inventory/materials') return reply({ provider: 'p', stale: false, as_of: 'x', items: [] });
      if (url.includes('types') || url.includes('catalog')) return reply([]);
      if (url.match(/\/api\/v1\/printers\/\d+\/profiles/)) return reply({ print_profiles: [], filament_profiles: [] });
      if (url.match(/\/api\/v1\/printers\/\d+$/)) return reply(MOCK_API_PRINTER);
      return reply({});
    }));
    render(<FleetScreen />);
  }

  it('no provider: no Scan spool button', async () => {
    boot([], null);
    await screen.findByText('Atlas');
    await waitFor(() => expect(screen.queryByRole('button', { name: /scan spool/i })).toBeNull());
  });

  it('a provider without LABEL_SCAN: no Scan spool button', async () => {
    boot([mkPlugin({ id: 'p', capabilities: ['TRACKS_WEIGHT'] })], 'p');
    await screen.findByText('Atlas');
    await new Promise(r => setTimeout(r, 30));
    expect(screen.queryByRole('button', { name: /scan spool/i })).toBeNull();
  });

  it('a provider with LABEL_SCAN: the button is offered', async () => {
    boot([mkPlugin({ id: 'p', capabilities: ['LABEL_SCAN'] })], 'p');
    expect(await screen.findByRole('button', { name: /scan spool/i })).toBeTruthy();
  });

  it('no provider: the slot editor offers only manual type/colour, no spool picker', async () => {
    boot([], null);
    fireEvent.click(await screen.findByText('Atlas'));
    fireEvent.click(await screen.findByRole('button', { name: /change/i }));
    expect(await screen.findByPlaceholderText('Type (e.g. PLA)')).toBeTruthy();
    expect(screen.queryByPlaceholderText(/^Search spools/)).toBeNull();
  });
});

describe('FleetScreen — edit printer slicer preference (BIZ-291)', () => {
  afterEach(() => { vi.unstubAllGlobals(); });

  const plugin = (id: string, name: string, enabled = true, cap = 'gcode.produce') =>
    ({ id, name, enabled, provides: [{ capability: cap }] });

  async function openEdit(apiPrinter: object, plugins: object[]) {
    const calls: Array<[string, RequestInit | undefined]> = [];
    vi.stubGlobal('WebSocket', MockWS);
    vi.stubGlobal('fetch', vi.fn((url: string, init?: RequestInit) => {
      calls.push([url, init]);
      if (url === '/api/v1/fleet') return Promise.resolve(jsonResponse([SPOOL_INTEGRATION]));
      if (url === '/api/v1/plugins') return Promise.resolve(jsonResponse({ plugins, selections: {} }));
      if (/\/api\/v1\/printers\/\d+$/.test(url) && !init?.method) return Promise.resolve(jsonResponse(apiPrinter));
      return Promise.resolve(jsonResponse(url.includes('types') || url.includes('catalog') ? [] : {}));
    }));
    render(<FleetScreen />);
    fireEvent.click(await screen.findByText('Atlas'));
    fireEvent.click(await screen.findByTitle('Edit printer'));
    return calls;
  }
  const patchBody = (calls: Array<[string, RequestInit | undefined]>) =>
    jsonBodyOf(calls.find(([, i]) => i?.method === 'PATCH')![1]);
  const save = async () => {
    const btn = await screen.findByRole<HTMLButtonElement>('button', { name: /save changes/i });
    await waitFor(() => expect(btn.disabled).toBe(false));
    fireEvent.click(btn);
  };

  it('hides the choice while only one slicer is enabled and never sends the field', async () => {
    const calls = await openEdit({ ...MOCK_API_PRINTER }, [plugin('laminus', 'Laminus')]);
    await screen.findByText(/set by an availability schedule/);
    expect(screen.queryByLabelText(/slice jobs for this printer with/i)).toBeNull();
    await save();
    await waitFor(() => expect(calls.some(([, i]) => i?.method === 'PATCH')).toBe(true));
    expect('preferred_slicer_plugin_id' in patchBody(calls)).toBe(false);
  });

  it('offers only enabled gcode.produce plugins and saves the chosen one', async () => {
    const calls = await openEdit({ ...MOCK_API_PRINTER, preferred_slicer_plugin_id: null },
      [plugin('laminus', 'Laminus'), plugin('other', 'Other Slicer'), plugin('off', 'Off Slicer', false), plugin('bambu', 'Bambu', true, 'printer.client')]);
    const select = await screen.findByLabelText<HTMLSelectElement>(/slice jobs for this printer with/i);
    expect([...select.options].map(o => o.value)).toEqual(['', 'laminus', 'other']);
    fireEvent.change(select, { target: { value: 'other' } });
    await save();
    await waitFor(() => expect(calls.some(([, i]) => i?.method === 'PATCH')).toBe(true));
    expect(patchBody(calls).preferred_slicer_plugin_id).toBe('other');
  });

  it('shows a stored preference whose plugin is gone, and choosing the default clears it with null', async () => {
    const calls = await openEdit({ ...MOCK_API_PRINTER, preferred_slicer_plugin_id: 'gone' }, [plugin('laminus', 'Laminus')]);
    const select = await screen.findByLabelText<HTMLSelectElement>(/slice jobs for this printer with/i);
    await waitFor(() => expect(select.value).toBe('gone'));
    expect(screen.getByRole('option', { name: /gone \(disabled or removed\)/ })).toBeTruthy();
    fireEvent.change(select, { target: { value: '' } });
    await save();
    await waitFor(() => expect(calls.some(([, i]) => i?.method === 'PATCH')).toBe(true));
    expect(patchBody(calls).preferred_slicer_plugin_id).toBeNull();
  });

  it('leaves a stored preference alone when the user does not touch it', async () => {
    const calls = await openEdit({ ...MOCK_API_PRINTER, preferred_slicer_plugin_id: 'laminus' },
      [plugin('laminus', 'Laminus'), plugin('other', 'Other')]);
    await screen.findByLabelText(/slice jobs for this printer with/i);
    await save();
    await waitFor(() => expect(calls.some(([, i]) => i?.method === 'PATCH')).toBe(true));
    expect('preferred_slicer_plugin_id' in patchBody(calls)).toBe(false);
  });
});

// ── Edit printer: the nozzle variant replaces the per-printer slicer profile picker (BIZ-294) ───
describe('FleetScreen — edit printer nozzle variant', () => {
  afterEach(() => { vi.unstubAllGlobals(); });

  const MODEL = 'model-ecc';
  const row = (id: number, d: number, flow: string, profile: string, is_default = false) =>
    ({ id, model_uuid: MODEL, provider_plugin_id: 'laminus', nozzle_diameter_mm: d, flow, machine_profile: profile, is_default });
  const MAPPED = [row(1, 0.4, 'standard', 'ECC 0.4', true), row(2, 0.6, 'standard', 'ECC 0.6'), row(3, 0.4, 'high_flow', 'ECC 0.4 HF')];
  const SLICING = { machine_profile: 'ECC 0.4', machine_profile_reason: null, model_uuid: MODEL, model_label: 'Elegoo Centauri Carbon', nozzle_variant: null };

  async function openEdit(apiPrinter: object, mappings: object[] = MAPPED, suggestions: object = {}) {
    const calls: Array<[string, RequestInit | undefined]> = [];
    vi.stubGlobal('WebSocket', MockWS);
    vi.stubGlobal('fetch', vi.fn((url: string, init?: RequestInit) => {
      calls.push([url, init]);
      if (url === '/api/v1/fleet') return Promise.resolve(jsonResponse([SPOOL_INTEGRATION]));
      if (url.startsWith(`/api/v1/printer-models/${MODEL}/slicer-profiles/suggestions`)) return Promise.resolve(jsonResponse(suggestions));
      if (url === `/api/v1/printer-models/${MODEL}/slicer-profiles`) return Promise.resolve(jsonResponse(mappings));
      if (/\/api\/v1\/printers\/\d+$/.test(url) && !init?.method) return Promise.resolve(jsonResponse(apiPrinter));
      return Promise.resolve(jsonResponse(url.includes('types') || url.includes('catalog') ? [] : {}));
    }));
    render(<FleetScreen />);
    fireEvent.click(await screen.findByText('Atlas'));
    fireEvent.click(await screen.findByTitle('Edit printer'));
    return calls;
  }
  const patchBody = (calls: Array<[string, RequestInit | undefined]>) =>
    jsonBodyOf(calls.find(([, i]) => i?.method === 'PATCH')![1]);
  const save = async () => {
    const btn = await screen.findByRole<HTMLButtonElement>('button', { name: /save changes/i });
    await waitFor(() => expect(btn.disabled).toBe(false));
    fireEvent.click(btn);
  };

  it('no longer offers a per-printer Orca make/model picker, and saving never touches the printer\'s profile override', async () => {
    const calls = await openEdit({ ...MOCK_API_PRINTER, ...SLICING, machine_profile_override: 'Custom preset' });
    await screen.findByLabelText('Nozzle fitted');
    expect(screen.queryByLabelText('Make')).toBeNull();
    expect(screen.queryByText('Slicer profile')).toBeNull();
    await save();
    await waitFor(() => expect(calls.some(([, i]) => i?.method === 'PATCH')).toBe(true));
    expect('machine_profile_override' in patchBody(calls)).toBe(false);
  });

  it('lists only the variants the printer\'s model has a profile for, the default first, and saves the chosen nozzle', async () => {
    const calls = await openEdit({ ...MOCK_API_PRINTER, ...SLICING });
    const select = await screen.findByLabelText<HTMLSelectElement>('Nozzle fitted');
    await waitFor(() => expect([...select.options].map(o => o.textContent)).toEqual(
      ['Model default (0.4mm)', '0.4mm · ECC 0.4', '0.4mm high-flow · ECC 0.4 HF', '0.6mm · ECC 0.6']));
    expect(screen.getByText('ECC 0.4')).toBeInTheDocument();                 // what it slices with now

    fireEvent.change(select, { target: { value: '0.6|standard' } });
    await save();

    await waitFor(() => expect(calls.some(([, i]) => i?.method === 'PATCH')).toBe(true));
    expect(patchBody(calls).nozzle_variant).toEqual({ diameter_mm: 0.6, flow: 'standard' });
  });

  it('shows a stored variant, and going back to the model default saves null', async () => {
    const calls = await openEdit({ ...MOCK_API_PRINTER, ...SLICING, nozzle_variant: { diameter_mm: 0.4, flow: 'high_flow' }, machine_profile: 'ECC 0.4 HF' });
    const select = await screen.findByLabelText<HTMLSelectElement>('Nozzle fitted');
    await waitFor(() => expect(select.value).toBe('0.4|high_flow'));

    fireEvent.change(select, { target: { value: '' } });
    await save();

    await waitFor(() => expect(calls.some(([, i]) => i?.method === 'PATCH')).toBe(true));
    expect(patchBody(calls).nozzle_variant).toBeNull();
  });

  it('adds a nozzle the model has no profile for, then saves the printer with it', async () => {
    const calls = await openEdit({ ...MOCK_API_PRINTER, ...SLICING, slicer_plugin_id: 'laminus', model_slicer_plugin_id: 'laminus' }, undefined,
      { provider_plugin_id: 'laminus', available: true, error: null, candidates: [], variants: [{ name: 'ECC 0.2', nozzle_diameter_mm: 0.2, flow: 'standard', ref: 'r' }] });
    await screen.findByRole('option', { name: '0.2mm · ECC 0.2' });
    fireEvent.change(screen.getByLabelText('Nozzle fitted'), { target: { value: '0.2|standard' } });
    await save();
    await waitFor(() => expect(calls.filter(([, i]) => i?.method && i.method !== 'GET').map(([u, i]) => `${i!.method} ${u}`)).toEqual([
      `POST /api/v1/printer-models/${MODEL}/slicer-profiles`, expect.stringMatching(/^PATCH .*printers/)]));
    expect(patchBody(calls).nozzle_variant).toEqual({ diameter_mm: 0.2, flow: 'standard' });
  });

  it('sends the stored variant back unchanged when it is not touched', async () => {
    const calls = await openEdit({ ...MOCK_API_PRINTER, ...SLICING, nozzle_variant: { diameter_mm: 0.6, flow: 'standard' } });
    await waitFor(() => expect((screen.getByLabelText<HTMLSelectElement>('Nozzle fitted')).value).toBe('0.6|standard'));
    await save();
    await waitFor(() => expect(calls.some(([, i]) => i?.method === 'PATCH')).toBe(true));
    expect(patchBody(calls).nozzle_variant).toEqual({ diameter_mm: 0.6, flow: 'standard' });
  });

  it('says where to set the profile when the model has none', async () => {
    await openEdit({ ...MOCK_API_PRINTER, ...SLICING, machine_profile: null, machine_profile_reason: 'no machine profile for Centauri Carbon default nozzle' }, []);
    expect(await screen.findByText(/no machine profile for Centauri Carbon default nozzle/)).toBeInTheDocument();
    expect(screen.getByText(/Settings → Printer models/)).toBeInTheDocument();
  });

  it('has no nozzle choice for a printer without a registered model', async () => {
    await openEdit({ ...MOCK_API_PRINTER, ...SLICING, model_uuid: null, model_label: null });
    expect(await screen.findByText(/no registered model/)).toBeInTheDocument();
    expect(screen.queryByLabelText('Nozzle fitted')).toBeNull();
  });
});

describe('FleetScreen — availability schedule (BIZ-403)', () => {
  const SCHED = { id: 2, name: 'Day shift', start_time: '08:00', end_time: '18:00', printer_ids: [1], available_now: false,
    next_event: { kind: 'start', at: '2099-01-01T08:00:00Z' } };
  beforeEach(() => { MockWS.instances = []; vi.stubGlobal('WebSocket', MockWS); });
  afterEach(() => vi.unstubAllGlobals());

  function boot(printer: () => FleetPrinter) {
    const calls: Array<{ url: string; method: string; body?: string }> = [];
    vi.stubGlobal('fetch', vi.fn((url: string, init?: RequestInit) => {
      const method = init?.method ?? 'GET';
      calls.push({ url, method, body: typeof init?.body === 'string' ? init.body : undefined });
      if (url === '/api/v1/schedules') return Promise.resolve(jsonResponse([SCHED]));
      if (url === '/api/v1/maintenance/status') return Promise.resolve(jsonResponse([]));
      if (method === 'PATCH') return Promise.resolve(jsonResponse({}));
      return Promise.resolve(jsonResponse([printer()]));
    }));
    return calls;
  }

  it('shows the schedule and explains a manual switch-on outside its window', async () => {
    const idleOff: FleetPrinter = { ...PRINTER_1, state: 'IDLE', progress: 0, remaining_time: 0, current_print: null, queue_on: false,
      schedule_id: 2, schedule_paused: false };
    const calls = boot(() => idleOff);
    render(<FleetScreen />);
    fireEvent.click(await screen.findByText('Forge'));
    expect(await screen.findByText('On schedule: Day shift')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: /queue off/i }));
    expect((await screen.findByText(/^Outside "Day shift"/)).textContent).toContain('stays on until the schedule');
    expect(JSON.parse(calls.find(c => c.method === 'PATCH')!.body!)).toEqual({ queue_on: true });
  });

  it('shows no schedule badge for an unscheduled printer and never fetches schedules', async () => {
    const calls = boot(() => ({ ...PRINTER_1, schedule_id: null, schedule_paused: false }));
    render(<FleetScreen />);
    fireEvent.click(await screen.findByText('Forge'));
    await screen.findByText(/capable:/i);
    expect(screen.queryByText(/On schedule/)).toBeNull();
    expect(screen.getByText('No schedule')).toBeTruthy();
    expect(calls.some(c => c.url === '/api/v1/schedules')).toBe(false);
  });
});

describe('FleetScreen load states and chrome', () => {
  beforeEach(() => { MockWS.instances = []; vi.stubGlobal('WebSocket', MockWS); });
  afterEach(() => { vi.unstubAllGlobals(); });

  it('says the fleet could not load, and Retry loads it', async () => {
    let fleetUp = false;
    vi.stubGlobal('fetch', vi.fn((url: string) => {
      if (url.startsWith('/api/v1/fleet')) {
        return Promise.resolve(fleetUp ? jsonResponse([PRINTER_1]) : new Response('down', { status: 502 }));
      }
      return Promise.resolve(jsonResponse([]));
    }));
    vi.spyOn(console, 'error').mockImplementation(() => {});
    render(<FleetScreen />);
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent("Couldn't load the fleet");
    fleetUp = true;
    await userEvent.click(within(alert).getByRole('button', { name: /Retry/ }));
    await waitFor(() => expect(screen.getByText(/^1 printer$/)).toBeInTheDocument());
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('shows a printer card status once (no second pill over the camera) and no dead "Sync now"', async () => {
    mockFetch([PRINTER_1]);
    const { container } = render(<FleetScreen />);
    await waitFor(() => expect(screen.getByText(/^1 printer$/)).toBeInTheDocument());
    expect(container.querySelectorAll('.video .pill')).toHaveLength(0);
    expect(container.querySelectorAll('.card .pill').length).toBeGreaterThan(0);
    expect(screen.queryByRole('button', { name: /Sync now/ })).toBeNull();
  });
});
