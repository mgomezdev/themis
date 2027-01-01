import { describe, it, expect, vi, beforeEach } from 'vitest';
import { apiPrinter } from '../test/apiFixtures';
import { jsonBodyOf } from '../test/requestBody';
import { act, render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { EditForm } from './PrintersScreen';
import type { PrinterType } from '../api/printers';
import { printerType } from '../test/printerTypes';
import { asPrinterId } from '../api/ids';

const TYPES: PrinterType[] = [
  printerType({ plugin_id: 'bambu', manufacturer_id: 'bambu', manufacturer_name: 'Bambu Lab', model_id: 'p1s', display_name: 'P1S' }),
];
const PRINTER = apiPrinter({
  id: asPrinterId(7), name: 'Iris', printer_type: 'bambu', plugin_id: 'bambu', manufacturer_id: 'bambu', model_id: 'p1s', model_uuid: 'model-p1s', connection_config: {},
  awaiting_plate_clear: false, orca_printer_profiles: [], machine_profile_override: null,
  nozzle_variant: null, machine_profile: 'Bambu Lab P1S 0.4 nozzle', machine_profile_reason: null, model_label: 'Bambu Lab P1S',
  enabled: true, queue_on: true, configured: true, config_error: null, connected: true,
  loaded_filaments: [{ slot: 0, filament_id: 'GFL99', name: 'PLA', type: 'PLA', color: '#fff' }],
  build_plate_type: null,
  no_snapshots_while_idle: false,
  bed_x_mm: 256,
  bed_y_mm: 256,
  machine_rate_per_hour: null,
  preferred_slicer_plugin_id: null, slice_overrides: {},
  default_process_profile: null,
  single_colour_only: false, bed_z_mm: null, waiver_flag_at: 0, waiver_stop_at: 0, test_print_job_id: null,
  schedule_id: null,
  schedule_paused: false,
});

const row = (id: number, d: number, flow: string, profile: string, is_default = false) =>
  ({ id, model_uuid: 'model-p1s', provider_plugin_id: 'laminus', nozzle_diameter_mm: d, flow, machine_profile: profile, is_default });
const ROWS = [row(1, 0.4, 'standard', 'Bambu Lab P1S 0.4 nozzle', true), row(2, 0.6, 'standard', 'Bambu Lab P1S 0.6 nozzle')];

const patchBody = () => {
  const patch = vi.mocked(fetch).mock.calls.find(c => /\/printers\/7$/.test(c[0] as string) && (c[1] as RequestInit)?.method === 'PATCH');
  if (!patch) throw new Error('no PATCH recorded');
  return jsonBodyOf(patch[1] as RequestInit);
};

beforeEach(() => {
  vi.restoreAllMocks();
  vi.stubGlobal('fetch', vi.fn((url: string, init?: RequestInit) => {
    if (url.includes('/orca-machine-catalog')) return Promise.resolve(new Response('[]', { status: 200 }));
    if (url === '/api/v1/printer-models/model-p1s/slicer-profiles') return Promise.resolve(new Response(JSON.stringify(ROWS), { status: 200 }));
    if (url === '/api/v1/plugins') return Promise.resolve(new Response(JSON.stringify({ plugins: [], selections: {} }), { status: 200 }));
    if (url.match(/\/printers\/7\/profiles$/)) return Promise.resolve(new Response(JSON.stringify({ print_profiles: ['0.20mm Standard @BBL', '0.12mm Fine @BBL'], filament_profiles: ['Generic PLA @BBL', 'PolyTerra PLA @BBL'] }), { status: 200 }));
    if (url === '/api/v1/jobs/override-settings') return Promise.resolve(new Response(JSON.stringify([
      { key: 'enable_support', label: 'Enable supports', kind: 'bool', options: ['0', '1'] },
      { key: 'brim_type', label: 'Brim type', kind: 'enum', options: ['auto_brim', 'outer_only', 'no_brim'] },
    ]), { status: 200 }));
    if (url.match(/\/printers\/7$/) && init?.method === 'PATCH') return Promise.resolve(new Response(JSON.stringify(PRINTER), { status: 200 }));
    return Promise.resolve(new Response('[]', { status: 200 }));
  }));
});

describe('EditForm per-tray mapping', () => {
  it('saves a chosen filament_profile on the slot', async () => {
    const fetchMock = vi.mocked(fetch);
    render(<EditForm printer={PRINTER} types={TYPES} onSave={() => {}} onCancel={() => {}} />);
    // filament-profile select for slot 0 populated from /profiles
    const sel = await screen.findByLabelText('Filament profile for slot 1');
    fireEvent.change(sel, { target: { value: 'Generic PLA @BBL' } });
    fireEvent.click(screen.getByRole('button', { name: /^Save$/ }));
    await waitFor(() => {
      const patch = fetchMock.mock.calls.find(c => /\/printers\/7$/.test(c[0] as string) && (c[1] as RequestInit)?.method === 'PATCH');
      expect(patch).toBeTruthy();
      const body = jsonBodyOf<{ loaded_filaments: { filament_profile: string }[] }>(patch![1]);
      expect(body.loaded_filaments[0]!.filament_profile).toBe('Generic PLA @BBL');
    });
  });
});

describe('EditForm slot conflicts (filament matching)', () => {
  const bound = { ...PRINTER, loaded_filaments: [
    { slot: 0, filament_id: null, name: 'PLA', type: 'PLA', subtype: 'standard', color: '#fff', reported: true, inventory: { provider: 'spoolman', spool_ref: '9' } },
    { slot: 1, filament_id: null, name: 'PETG', type: 'PETG', subtype: 'standard', color: '#000', reported: true, inventory: { provider: 'spoolman', spool_ref: '4' } },
  ] };

  it('flags exactly the slots the server reports as in conflict with their bound spool', async () => {
    const base = vi.mocked(fetch).getMockImplementation()!;
    vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) =>
      url === '/api/v1/printers/7/slot-conflicts' ? new Response(JSON.stringify({ conflicts: [1] }), { status: 200 }) : base(url, init)));
    render(<EditForm printer={bound} types={TYPES} onSave={() => {}} onCancel={() => {}} />);
    const flags = await screen.findAllByTestId('slot-conflict');
    expect(flags).toHaveLength(1);
    expect(flags[0]!.closest('.card')?.textContent).toMatch(/Slot 2/);              // slot index 1 = "Slot 2"
  });

  it('stays open after a save the printer did not take, and sets the slot on the printer on request', async () => {
    const onSave = vi.fn(); const onCancel = vi.fn();
    const base = vi.mocked(fetch).getMockImplementation()!;
    const blue = { ...bound, loaded_filaments: [{ ...bound.loaded_filaments[0], color: '#27B2D0' }, bound.loaded_filaments[1]] };
    let onPrinter = false;
    vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
      const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200 });
      if (url === '/api/v1/printers/7/slot-conflicts') return json({ conflicts: onPrinter ? [] : [0], writable: true });
      if (url === '/api/v1/printers/7/slots/0/set-on-printer') { onPrinter = true; return json({ slot: 0, error: null }); }
      if (url === '/api/v1/printers/7' && init?.method === 'PATCH') return json({ ...bound, slot_writes: [{ slot: 0, error: 'The printer is printing.' }] });
      if (url === '/api/v1/printers/7') return json(blue);
      return base(url, init);
    }));
    render(<EditForm printer={bound} types={TYPES} onSave={onSave} onCancel={onCancel} />);
    await screen.findByTestId('slot-conflict');
    fireEvent.click(screen.getByRole('button', { name: /^Save$/ }));
    expect((await screen.findByText(/was not set on the printer/)).textContent).toBe('Saved, but slot 1 was not set on the printer. The printer is printing.');
    expect(onSave).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: 'Set it on the printer' }));
    await waitFor(() => expect(screen.queryByTestId('slot-conflict')).toBeNull());
    expect(screen.queryByText(/was not set on the printer/)).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Close' }));                  // it was saved: the list must reload
    expect([onSave.mock.calls.length, onCancel.mock.calls.length]).toEqual([1, 0]);
  });

  it('shows no flag when the server reports no conflicts', async () => {
    render(<EditForm printer={bound} types={TYPES} onSave={() => {}} onCancel={() => {}} />);
    await screen.findByLabelText('Filament profile for slot 1');
    expect(screen.queryByTestId('slot-conflict')).toBeNull();
  });
});

describe('EditForm nozzle variant (BIZ-294)', () => {
  it('replaces the per-printer make/model picker with the nozzles its model has a profile for, and saves the chosen one', async () => {
    render(<EditForm printer={PRINTER} types={TYPES} onSave={() => {}} onCancel={() => {}} />);
    const select = await screen.findByLabelText<HTMLSelectElement>('Nozzle fitted');
    await waitFor(() => expect([...select.options].map(o => o.textContent)).toEqual(['Model default (0.4mm)', '0.4mm · Bambu Lab P1S 0.4 nozzle', '0.6mm · Bambu Lab P1S 0.6 nozzle']));
    expect(screen.queryByLabelText('Make')).toBeNull();

    fireEvent.change(select, { target: { value: '0.6|standard' } });
    fireEvent.click(screen.getByRole('button', { name: /^Save$/ }));

    await waitFor(() => expect(patchBody()).toBeTruthy());
    expect(patchBody().nozzle_variant).toEqual({ diameter_mm: 0.6, flow: 'standard' });
    expect(patchBody()).not.toHaveProperty('machine_profile_override');
    expect(patchBody()).not.toHaveProperty('orca_printer_profiles');
  });

  it('keeps the printer on the model default (null) when no nozzle is chosen', async () => {
    render(<EditForm printer={PRINTER} types={TYPES} onSave={() => {}} onCancel={() => {}} />);
    await screen.findByLabelText('Nozzle fitted');
    fireEvent.click(screen.getByRole('button', { name: /^Save$/ }));
    await waitFor(() => expect(patchBody()).toBeTruthy());
    expect(patchBody().nozzle_variant).toBeNull();
  });

  it('switches the available mappings to the chosen slicer and saves a high-flow override for this printer', async () => {
    const base = vi.mocked(fetch).getMockImplementation()!;
    vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
      if (url === '/api/v1/plugins') return Response.json({
        plugins: ['laminus', 'alternate'].map(id => ({ id, name: id, enabled: true, provides: [{ capability: 'gcode.produce' }] })),
        selections: { 'gcode.produce': 'alternate' },
      });
      if (url.endsWith('/slicer-profiles')) return Response.json([
        ...ROWS, { ...row(3, 0.4, 'high_flow', 'Alt high-flow', true), provider_plugin_id: 'alternate' },
      ]);
      return base(url, init);
    }));
    render(<EditForm printer={{ ...PRINTER, slicer_plugin_id: 'laminus', model_slicer_plugin_id: 'laminus' }}
                     types={TYPES} onSave={() => {}} onCancel={() => {}} />);
    const slicer = await screen.findByLabelText('Slice jobs for this printer with');
    await screen.findByRole('option', { name: /Model default slicer \(laminus\)/ });
    expect(screen.queryByRole('option', { name: /Alt high-flow/ })).toBeNull();
    fireEvent.change(slicer, { target: { value: 'alternate' } });
    expect(await screen.findByRole('option', { name: '0.4mm high-flow · Alt high-flow' })).toBeTruthy();
    expect(screen.queryByRole('option', { name: /0.6mm · Bambu Lab/ })).toBeNull();
    fireEvent.change(screen.getByLabelText('Nozzle fitted'), { target: { value: '0.4|high_flow' } });
    expect(screen.getByText('Alt high-flow')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: /^Save$/ }));
    await waitFor(() => expect(patchBody()).toMatchObject({
      preferred_slicer_plugin_id: 'alternate', nozzle_variant: { diameter_mm: 0.4, flow: 'high_flow' },
    }));
  });

  it('keeps a custom machine profile on the slicer it was entered for', async () => {
    const printer = { ...PRINTER, slicer_plugin_id: 'laminus', model_slicer_plugin_id: 'laminus' };
    render(<EditForm printer={printer} types={TYPES} onSave={() => {}} onCancel={() => {}} />);
    fireEvent.click(screen.getByText('Machine profile override'));
    fireEvent.change(screen.getByLabelText('Custom machine profile'), { target: { value: 'P1S High Flow Lab' } });
    fireEvent.click(screen.getByRole('button', { name: /^Save$/ }));
    await waitFor(() => expect(patchBody()).toMatchObject({
      preferred_slicer_plugin_id: 'laminus', machine_profile_override: 'P1S High Flow Lab',
    }));
  });
});

describe('EditForm slicer profile and nozzle for one printer (BIZ-456)', () => {
  const ON_LAMINUS = { ...PRINTER, slicer_plugin_id: 'laminus', model_slicer_plugin_id: 'laminus' };
  const suggestion = (d: number) => ({ name: `Bambu Lab P1S ${d} nozzle`, nozzle_diameter_mm: d, flow: 'standard', ref: `m${d}` });
  type Call = { url: string; method: string; body: Record<string, unknown> | null };

  /** The API with a mapping table that POSTs really change, and process profiles per machine profile. */
  function api(mapped: ReturnType<typeof row>[], postStatus = 201, alternate = false) {
    const rows = [...mapped];
    const calls: Call[] = [];
    const base = vi.mocked(fetch).getMockImplementation()!;
    vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? 'GET';
      calls.push({ url, method, body: init?.body ? jsonBodyOf(init) : null });
      if (url === '/api/v1/plugins') return Response.json({
        plugins: ['laminus', ...(alternate ? ['alternate'] : [])].map(id => ({ id, name: id, enabled: true, provides: [{ capability: 'gcode.produce' }] })), selections: { 'gcode.produce': 'laminus' },
      });
      if (url.includes('/slicer-profiles/suggestions')) return Response.json({ provider_plugin_id: new URL(url, 'http://x').searchParams.get('provider_plugin_id') ?? 'laminus', available: true, error: null,
        candidates: [0.4, 0.2].map(d => ({ ...suggestion(d), confidence: 1, match_reason: 'exact_model' })), variants: [0.2, 0.4, 0.8].map(suggestion) });
      if (url.endsWith('/slicer-profiles') && method === 'POST') {
        if (postStatus !== 201) return Response.json({ detail: 'nope' }, { status: postStatus });
        const body = jsonBodyOf<{ nozzle_diameter_mm: number; flow: string; machine_profile: string; is_default: boolean }>(init);
        rows.push(row(rows.length + 1, body.nozzle_diameter_mm, body.flow, body.machine_profile, body.is_default));
        return Response.json(rows[rows.length - 1], { status: 201 });
      }
      if (url.endsWith('/slicer-profiles')) return Response.json(rows);
      if (url.includes('/printers/7/profiles')) {
        const machine = new URL(url, 'http://x').searchParams.get('machine_profile') ?? 'saved';
        return Response.json({ print_profiles: [`Process for ${machine}`], filament_profiles: [] });
      }
      return base(url, init);
    }));
    return { calls, writes: () => calls.filter(c => c.method !== 'GET').map(c => `${c.method} ${c.url}`) };
  }
  const options = (label: string) => [...screen.getByLabelText<HTMLSelectElement>(label).options].map(o => o.textContent);

  it('lets the model get its first slicer profile in the form, which fills the nozzle and process lists', async () => {
    const { calls } = api([]);
    render(<EditForm printer={{ ...ON_LAMINUS, machine_profile: null }} types={TYPES} onSave={() => {}} onCancel={() => {}} />);
    fireEvent.click(await screen.findByRole('radio', { name: /Bambu Lab P1S 0.4 nozzle/ }));
    expect(screen.queryByLabelText('Nozzle fitted')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Confirm profile' }));

    await screen.findByLabelText('Nozzle fitted');
    expect(calls.find(c => c.method === 'POST')!.body).toMatchObject({ machine_profile: 'Bambu Lab P1S 0.4 nozzle', nozzle_diameter_mm: 0.4, is_default: true });
    await waitFor(() => expect(options('Nozzle fitted')).toContain('Model default (0.4mm)'));
    await waitFor(() => expect(options('Default process profile')).toEqual(['— none —', 'Process for Bambu Lab P1S 0.4 nozzle']));
  });

  it('offers a nozzle the model has no profile for, and adds it (never as the default) before saving the printer', async () => {
    const { calls, writes } = api(ROWS);
    render(<EditForm printer={ON_LAMINUS} types={TYPES} onSave={() => {}} onCancel={() => {}} />);
    await waitFor(() => expect(options('Nozzle fitted')).toEqual(['Model default (0.4mm)', '0.4mm · Bambu Lab P1S 0.4 nozzle', '0.6mm · Bambu Lab P1S 0.6 nozzle',
      '0.2mm · Bambu Lab P1S 0.2 nozzle', '0.8mm · Bambu Lab P1S 0.8 nozzle']));
    fireEvent.change(screen.getByLabelText('Nozzle fitted'), { target: { value: '0.2|standard' } });
    await waitFor(() => expect(options('Default process profile')).toContain('Process for Bambu Lab P1S 0.2 nozzle'));
    expect(writes()).toEqual([]);                                  // choosing alone changes nothing
    fireEvent.click(screen.getByRole('button', { name: /^Save$/ }));

    await waitFor(() => expect(writes()).toEqual(['POST /api/v1/printer-models/model-p1s/slicer-profiles', 'PATCH /api/v1/printers/7']));
    expect(calls.find(c => c.method === 'POST')!.body).toEqual({ provider_plugin_id: 'laminus', nozzle_diameter_mm: 0.2, flow: 'standard',
      machine_profile: 'Bambu Lab P1S 0.2 nozzle', is_default: false });
    expect(patchBody().nozzle_variant).toEqual({ diameter_mm: 0.2, flow: 'standard' });
    expect(patchBody()).not.toHaveProperty('newMapping');
  });

  it('adds nothing when the choice goes back to a nozzle the model already has', async () => {
    const { writes } = api(ROWS);
    render(<EditForm printer={ON_LAMINUS} types={TYPES} onSave={() => {}} onCancel={() => {}} />);
    await waitFor(() => expect(options('Nozzle fitted')).toHaveLength(5));
    fireEvent.change(screen.getByLabelText('Nozzle fitted'), { target: { value: '0.2|standard' } });
    fireEvent.change(screen.getByLabelText('Nozzle fitted'), { target: { value: '0.6|standard' } });
    fireEvent.click(screen.getByRole('button', { name: /^Save$/ }));
    await waitFor(() => expect(writes()).toEqual(['PATCH /api/v1/printers/7']));
  });

  it('does not save the printer when the nozzle could not be added', async () => {
    const { writes } = api(ROWS, 500);
    render(<EditForm printer={ON_LAMINUS} types={TYPES} onSave={() => {}} onCancel={() => {}} />);
    await waitFor(() => expect(options('Nozzle fitted')).toHaveLength(5));
    fireEvent.change(screen.getByLabelText('Nozzle fitted'), { target: { value: '0.2|standard' } });
    fireEvent.click(screen.getByRole('button', { name: /^Save$/ }));
    expect(await screen.findByText('nope')).toBeTruthy();
    expect(writes()).toEqual(['POST /api/v1/printer-models/model-p1s/slicer-profiles']);
  });

  it('warns when the default process profile does not fit the chosen nozzle', async () => {
    api(ROWS);
    render(<EditForm printer={{ ...ON_LAMINUS, default_process_profile: 'Process for saved' }} types={TYPES} onSave={() => {}} onCancel={() => {}} />);
    await waitFor(() => expect(options('Nozzle fitted')).toHaveLength(5));
    expect(screen.queryByText(/This profile doesn’t fit/)).toBeNull();
    fireEvent.change(screen.getByLabelText('Nozzle fitted'), { target: { value: '0.6|standard' } });
    expect((await screen.findByText(/This profile doesn’t fit/)).textContent).toContain('Bambu Lab P1S 0.6 nozzle');
    expect(screen.getByLabelText<HTMLSelectElement>('Default process profile').value).toBe('Process for saved');
  });

  it('shows a nozzle the newly chosen slicer has no profile for as not mapped, until it is picked again', async () => {
    const { calls, writes } = api([row(1, 0.4, 'standard', 'Bambu Lab P1S 0.4 nozzle', true), row(2, 0.2, 'standard', 'Bambu Lab P1S 0.2 nozzle', false),
      { ...row(3, 0.4, 'standard', 'Alt 0.4', true), provider_plugin_id: 'alternate' }], 201, true);
    render(<EditForm printer={{ ...ON_LAMINUS, machine_profile: 'Bambu Lab P1S 0.2 nozzle', nozzle_variant: { diameter_mm: 0.2, flow: 'standard' } }} types={TYPES} onSave={() => {}} onCancel={() => {}} />);
    await waitFor(() => expect(screen.getByLabelText<HTMLSelectElement>('Nozzle fitted').value).toBe('0.2|standard'));
    fireEvent.change(screen.getByLabelText('Slice jobs for this printer with'), { target: { value: 'alternate' } });
    await waitFor(() => expect(options('Nozzle fitted')).toContain('0.2mm · Bambu Lab P1S 0.2 nozzle'));
    const nozzle = screen.getByLabelText<HTMLSelectElement>('Nozzle fitted');
    expect(nozzle.selectedOptions[0]!.textContent).toBe('0.2mm (not mapped)');

    fireEvent.change(nozzle, { target: { value: '0.2|standard' } });
    expect(nozzle.selectedOptions[0]!.textContent).toBe('0.2mm · Bambu Lab P1S 0.2 nozzle');
    // the other slicer may use the same profile name: ask it, not the saved one
    await waitFor(() => expect(calls.some(c => c.url.includes('/printers/7/profiles') && c.url.includes('provider_plugin_id=alternate'))).toBe(true));
    fireEvent.click(screen.getByRole('button', { name: /^Save$/ }));
    await waitFor(() => expect(writes()).toHaveLength(2));
    expect(calls.find(c => c.method === 'POST')!.body).toMatchObject({ provider_plugin_id: 'alternate', nozzle_diameter_mm: 0.2, is_default: false });
  });

  it('drops a nozzle picked for one slicer when another is chosen', async () => {
    const { writes } = api([...ROWS, { ...row(9, 0.4, 'standard', 'Alt 0.4', true), provider_plugin_id: 'alternate' }], 201, true);
    render(<EditForm printer={ON_LAMINUS} types={TYPES} onSave={() => {}} onCancel={() => {}} />);
    await waitFor(() => expect(options('Nozzle fitted')).toHaveLength(5));
    fireEvent.change(screen.getByLabelText('Nozzle fitted'), { target: { value: '0.2|standard' } });
    fireEvent.change(screen.getByLabelText('Slice jobs for this printer with'), { target: { value: 'alternate' } });
    fireEvent.click(screen.getByRole('button', { name: /^Save$/ }));
    await waitFor(() => expect(writes()).toEqual(['PATCH /api/v1/printers/7']));
    expect(patchBody().nozzle_variant).toBeNull();
  });

  it('does not add a nozzle again when it was added by an earlier, failed save', async () => {
    const rows = [...ROWS];
    const { mapNewNozzle } = await import('../api/slicerProfiles');
    const { writes } = api(rows);
    const draft = { newMapping: { provider_plugin_id: 'laminus', nozzle_diameter_mm: 0.2, flow: 'standard' as const, machine_profile: 'Bambu Lab P1S 0.2 nozzle' } };
    await mapNewNozzle('model-p1s', draft);
    await mapNewNozzle('model-p1s', draft);
    expect(writes()).toHaveLength(1);
  });

  it('asks for no process profiles while an override is half typed', async () => {
    const { calls } = api(ROWS);
    render(<EditForm printer={ON_LAMINUS} types={TYPES} onSave={() => {}} onCancel={() => {}} />);
    await waitFor(() => expect(options('Nozzle fitted')).toHaveLength(5));
    fireEvent.change(screen.getByLabelText('Custom machine profile'), { target: { value: 'P1' } });
    await act(async () => {});
    expect(calls.some(c => c.url.includes('machine_profile=P1&') || c.url.endsWith('machine_profile=P1'))).toBe(false);
  });

  it('records the chosen size on request when only the recorded one is wrong', async () => {
    api(ROWS);
    const topology = { tools: [{ id: 'T0', nozzle_mm: 0.4 }], positions: [{ id: '0', filament: null }], swapping: false };
    const printer = { ...ON_LAMINUS, topology, nozzle_variant: { diameter_mm: 0.6, flow: 'standard' as const } };
    render(<EditForm printer={printer} types={TYPES} onSave={() => {}} onCancel={() => {}} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Record 0.6mm' }));
    expect(screen.getByText('Save to record a 0.6mm nozzle.')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: /^Save$/ }));
    await waitFor(() => expect(patchBody()).toMatchObject({ nozzle_variant: { diameter_mm: 0.6, flow: 'standard' }, fit_nozzle: true }));
  });

  it('says so when the recorded nozzle size is not the one chosen, until another is chosen', async () => {
    api(ROWS);
    const topology = { tools: [{ id: 'T0', nozzle_mm: 0.8 }], positions: [{ id: '0', filament: null }], swapping: false };
    render(<EditForm printer={{ ...ON_LAMINUS, topology }} types={TYPES} onSave={() => {}} onCancel={() => {}} />);
    expect(await screen.findByText(/recorded with a 0.8mm nozzle/)).toBeTruthy();
    await waitFor(() => expect(options('Nozzle fitted')).toHaveLength(5));
    fireEvent.change(screen.getByLabelText('Nozzle fitted'), { target: { value: '0.6|standard' } });   // not the recorded size either
    expect(screen.queryByText(/recorded with a/)).toBeNull();
  });
});

describe('EditForm slicing defaults (BIZ-358)', () => {
  it('saves a default process profile from the printer’s compatible presets and the single-colour flag', async () => {
    render(<EditForm printer={PRINTER} types={TYPES} onSave={() => {}} onCancel={() => {}} />);
    const select = await screen.findByLabelText<HTMLSelectElement>('Default process profile');
    await waitFor(() => expect([...select.options].map(o => o.textContent)).toEqual(['— none —', '0.20mm Standard @BBL', '0.12mm Fine @BBL']));
    fireEvent.change(select, { target: { value: '0.12mm Fine @BBL' } });
    fireEvent.click(screen.getByLabelText(/Single colour only/));
    fireEvent.click(screen.getByRole('button', { name: /^Save$/ }));
    await waitFor(() => expect(patchBody()).toBeTruthy());
    expect(patchBody().default_process_profile).toBe('0.12mm Fine @BBL');
    expect(patchBody().single_colour_only).toBe(true);
  });

  it('shows the stored values and clears the default to null', async () => {
    render(<EditForm printer={{ ...PRINTER, default_process_profile: '0.20mm Standard @BBL', single_colour_only: true }}
                     types={TYPES} onSave={() => {}} onCancel={() => {}} />);
    const select = await screen.findByLabelText<HTMLSelectElement>('Default process profile');
    await waitFor(() => expect(select.value).toBe('0.20mm Standard @BBL'));
    expect((screen.getByLabelText<HTMLInputElement>(/Single colour only/)).checked).toBe(true);
    fireEvent.change(select, { target: { value: '' } });
    fireEvent.click(screen.getByRole('button', { name: /^Save$/ }));
    await waitFor(() => expect(patchBody()).toBeTruthy());
    expect(patchBody().default_process_profile).toBeNull();
  });
});

describe('EditForm build height (BIZ-363)', () => {
  it('saves a build height, and blank (or not a positive number) clears it to the profile height', async () => {
    render(<EditForm printer={{ ...PRINTER, bed_z_mm: 250 }} types={TYPES} onSave={() => {}} onCancel={() => {}} />);
    const z = screen.getByLabelText<HTMLInputElement>('Build height (mm)');
    expect(z.value).toBe('250');
    fireEvent.change(z, { target: { value: '320' } });
    fireEvent.click(screen.getByRole('button', { name: /^Save$/ }));
    await waitFor(() => expect(patchBody()).toBeTruthy());
    expect(patchBody().bed_z_mm).toBe(320);
  });

  it.each([[''], ['0'], ['-5']])('sends null for %j', async (value) => {
    render(<EditForm printer={{ ...PRINTER, bed_z_mm: 250 }} types={TYPES} onSave={() => {}} onCancel={() => {}} />);
    fireEvent.change(screen.getByLabelText('Build height (mm)'), { target: { value } });
    fireEvent.click(screen.getByRole('button', { name: /^Save$/ }));
    await waitFor(() => expect(patchBody()).toBeTruthy());
    expect(patchBody().bed_z_mm).toBeNull();
  });
});

describe('EditForm printer setting overrides', () => {
  it('saves a brim type picked for the printer and keeps the ones it already had', async () => {
    const { resetOverrideSettingsCache } = await import('../components/overrideSettings');
    resetOverrideSettingsCache();
    render(<EditForm printer={{ ...PRINTER, slice_overrides: { enable_support: '0' } }} types={TYPES} onSave={() => {}} onCancel={() => {}} />);
    const scope = await screen.findByTestId('printer-overrides');
    fireEvent.change(within(scope).getByLabelText('Add override'), { target: { value: 'brim_type' } });
    fireEvent.change(within(scope).getByLabelText('Brim type'), { target: { value: 'outer_only' } });
    fireEvent.click(screen.getByRole('button', { name: /^Save$/ }));
    await waitFor(() => expect(patchBody()?.slice_overrides).toEqual({ enable_support: '0', brim_type: 'outer_only' }));
  });
});
