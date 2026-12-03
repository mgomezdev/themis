import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Routes, Route } from 'react-router-dom';
import { EditJobScreen } from './EditJobScreen';
import * as queueApi from '../api/queue';

// ── Inventory mock ─────────────────────────────────────────────────────────────

vi.mock('../api/inventory', async importOriginal => ({
  ...(await importOriginal<typeof import('../api/inventory')>()),
  useInventory: vi.fn(),
  useMaterials: vi.fn(),
}));

import * as inventoryApi from '../api/inventory';
import { noInventory } from '../test/inventoryFixtures';
import { apiJobDetails, apiJobPrinterConfig } from '../test/apiFixtures';
import { jsonResponse } from '../test/fetchStub';
import { asFileId, asJobId, asPrinterId } from '../api/ids';

function mockSpoolmanDisconnected() {
  vi.mocked(inventoryApi.useInventory).mockReturnValue(noInventory());
  vi.mocked(inventoryApi.useMaterials).mockReturnValue([]);
}

// ── Queue API mock ────────────────────────────────────────────────────────────

vi.mock('../api/queue', async (importOriginal) => {
  const actual = await importOriginal<typeof queueApi>();
  return {
    ...actual,
    getJobDetails: vi.fn(),
    getModelFilaments: vi.fn().mockResolvedValue([]),
    updateJobConfigs: vi.fn(),
    getPrinterProfiles: vi.fn().mockResolvedValue({
      print_profiles: ['0.20mm Standard @U1'],
      filament_profiles: [],
    }),
  };
});

// ── Fixtures ──────────────────────────────────────────────────────────────────

const MULTI_PRINTER = {
  id: 3,
  name: 'U1',
  printer_type: 'snapmaker_extended',
  model_uuid: 'model-u1',
  model_label: 'Snapmaker U1',
  connection_config: {},
  awaiting_plate_clear: false,
  orca_printer_profiles: ['U1 Profile'],
  machine_profile: 'U1 Profile',
  enabled: true,
  connected: true,
  loaded_filaments: [
    { slot: 0, type: 'PLA',  color: '#ffffff', name: 'PLA White',  filament_profile: 'PLA @U1' },
    { slot: 1, type: 'PETG', color: '#000000', name: 'PETG Black', filament_profile: 'PETG @U1' },
    { slot: 2, type: 'TPU',  color: '#00ff00', name: 'TPU Green',  filament_profile: 'TPU @U1' },
  ],
};

const JOB_WITH_TOOL2 = apiJobDetails({
  id: asJobId(5),
  uploaded_file_id: asFileId(10),
  plate_number: 1,
  order_id: null,
  assigned_printer_id: null,
  queue_position: 1,
  status: 'blocked',
  overrides: null,
  block_reason: 'slice failed',
  created_at: '2026-06-08T00:00:00Z',
  updated_at: '2026-06-08T00:00:00Z',
  file: { id: asFileId(10), original_filename: 'part.3mf' },
  plate: { estimated_time: 600, filament_g: 15, thumbnail_path: null },
  assigned_printer: null,
  filament_grams_live: null,
  estimated_seconds_live: null,
  actual_filament_grams: null,
  actual_seconds: null,
  actual_filament_breakdown: null,
  deduction_skipped: null,
  estimate_status: null,
  estimate_seconds: null,
  estimate_filament_grams: null,
  estimate_filament_breakdown: null,
  estimate_preset_label: null,
  model_targets: [],
  filament_cost: null,
  not_before: null,
  save_slice: false, save_slice_name: null, allow_cached_slice: false, sliced_version_id: null, slice_cache_info: null,
  printer_configs: [
    apiJobPrinterConfig({
      printer_id: asPrinterId(3),
      printer_name: 'U1',
      printer_type: 'snapmaker_extended',
      print_profile: '0.20mm Standard @U1',
      filament_profile: 'TPU @U1',
      filament_manufacturer: null,
      filament_type: 'TPU',
      filament_subtype: 'standard',
      filament_color: '#00ff00',
      tool_index: 2,
      from_model_target: false,
      slice_failed: true,
      slice_error: 'profile mismatch',
      low_stock_warning: null,
    }),
  ],
});

const mockFetch = vi.fn();
vi.stubGlobal('fetch', mockFetch);
class FakeWS { onmessage: ((e: MessageEvent) => void) | null = null; close() {} }
vi.stubGlobal('WebSocket', FakeWS);

// ── Render helper ─────────────────────────────────────────────────────────────

function renderEditJob(jobId = 5) {
  return render(
    <MemoryRouter initialEntries={[`/jobs/${jobId}/edit`]}>
      <Routes>
        <Route path="/jobs/:id/edit" element={<EditJobScreen />} />
      </Routes>
    </MemoryRouter>,
  );
}

// ── Setup ─────────────────────────────────────────────────────────────────────

beforeEach(() => {
  vi.clearAllMocks();
  mockSpoolmanDisconnected();
  // Printers endpoint
  mockFetch.mockImplementation(() => Promise.resolve(jsonResponse([MULTI_PRINTER])));
  vi.mocked(queueApi.getJobDetails).mockResolvedValue(JOB_WITH_TOOL2);
  vi.mocked(queueApi.updateJobConfigs).mockResolvedValue({ id: 5, status: 'queued' } as never);
});

// ── Tests ─────────────────────────────────────────────────────────────────────

describe('EditJobScreen — tool_index round-trip', () => {
  it('pre-fills tool-select with the stored tool_index (2) from job printer_configs', async () => {
    renderEditJob();
    const sel = await screen.findByTestId('tool-select');
    expect((sel as HTMLSelectElement).value).toBe('2');
  });

  it('save payload includes tool_index matching the pre-filled selection', async () => {
    const user = userEvent.setup();
    renderEditJob();

    // Wait for the screen to load and the Save button to become enabled
    await screen.findByTestId('tool-select');
    const saveBtn = await screen.findByRole('button', { name: /Save & re-queue/i });

    // Print profile is already pre-filled (from the fixture), so isComplete should be true
    await waitFor(() => expect(saveBtn).not.toBeDisabled());

    await user.click(saveBtn);

    await waitFor(() => expect(vi.mocked(queueApi.updateJobConfigs)).toHaveBeenCalled());

    const [, configs] = vi.mocked(queueApi.updateJobConfigs).mock.calls[0]!;
    const cfg = configs[0]!;
    expect(cfg.tool_index).toBe(2);
    expect(cfg.printer_id).toBe(3);
    expect(cfg.print_profile).toBe('0.20mm Standard @U1');
  });

  it('changing tool selection updates the payload tool_index', async () => {
    const user = userEvent.setup();
    renderEditJob();

    const sel = await screen.findByTestId('tool-select');
    // Change to tool 0
    await user.selectOptions(sel, '0');
    expect((sel as HTMLSelectElement).value).toBe('0');

    const saveBtn = await screen.findByRole('button', { name: /Save & re-queue/i });
    await waitFor(() => expect(saveBtn).not.toBeDisabled());
    await user.click(saveBtn);

    await waitFor(() => expect(vi.mocked(queueApi.updateJobConfigs)).toHaveBeenCalled());
    const [, configs] = vi.mocked(queueApi.updateJobConfigs).mock.calls[0]!;
    expect(configs[0]!.tool_index).toBe(0);
  });

  it('selecting Any/default tool sends tool_index: null', async () => {
    const user = userEvent.setup();
    renderEditJob();

    const sel = await screen.findByTestId('tool-select');
    // Select "Any / default tool" (empty value)
    await user.selectOptions(sel, '');
    expect((sel as HTMLSelectElement).value).toBe('');

    const saveBtn = await screen.findByRole('button', { name: /Save & re-queue/i });
    await waitFor(() => expect(saveBtn).not.toBeDisabled());
    await user.click(saveBtn);

    await waitFor(() => expect(vi.mocked(queueApi.updateJobConfigs)).toHaveBeenCalled());
    const [, configs] = vi.mocked(queueApi.updateJobConfigs).mock.calls[0]!;
    expect(configs[0]!.tool_index).toBeNull();
  });
});

describe('EditJobScreen — test slice button', () => {
  it('shows the refresh icon next to its label, not a stringified element', async () => {
    renderEditJob();
    const btn = await screen.findByRole('button', { name: /Run test slice/ });
    expect(btn.textContent).not.toContain('[object Object]');
    expect(btn.querySelector('svg')).not.toBeNull();
  });
});

describe('EditJobScreen — isComplete relaxed (defer)', () => {
  it('Save button is enabled when only printProfile is set (no filament)', async () => {
    // Job has a print_profile but tool = null and no filament ask
    const jobDeferFilament: queueApi.ApiJobDetails = {
      ...JOB_WITH_TOOL2,
      printer_configs: [{
        ...JOB_WITH_TOOL2.printer_configs[0]!,
        filament_profile: null,
        filament_type: null,
        filament_color: null,
        tool_index: null,
      }],
    };
    vi.mocked(queueApi.getJobDetails).mockResolvedValue(jobDeferFilament);

    renderEditJob();
    const saveBtn = await screen.findByRole('button', { name: /Save & re-queue/i });
    await waitFor(() => expect(saveBtn).not.toBeDisabled());
  });
});

describe('EditJobScreen — the filament ask is the stored tuple', () => {
  const asked: queueApi.ApiJobDetails = {
    ...JOB_WITH_TOOL2,
    printer_configs: [{
      ...JOB_WITH_TOOL2.printer_configs[0]!,
      filament_profile: null, tool_index: null,
      filament_manufacturer: 'Acme', filament_type: 'PLA', filament_subtype: 'silk', filament_color: '#ff0000',
    }],
  };

  it('shows the stored tuple in the editor and saves an edit of one part with the others kept', async () => {
    vi.mocked(queueApi.getJobDetails).mockResolvedValue(asked);
    const user = userEvent.setup();
    renderEditJob();

    expect(await screen.findByTestId('filament-ask-manufacturer')).toHaveValue('Acme');
    expect(screen.getByTestId('filament-ask-type')).toHaveValue('PLA');
    expect(screen.getByTestId('filament-ask-subtype')).toHaveValue('silk');
    await user.selectOptions(screen.getByTestId('filament-ask-subtype'), 'plus');

    const saveBtn = await screen.findByRole('button', { name: /Save & re-queue/i });
    await waitFor(() => expect(saveBtn).not.toBeDisabled());
    await user.click(saveBtn);
    await waitFor(() => expect(vi.mocked(queueApi.updateJobConfigs)).toHaveBeenCalled());
    const [, configs] = vi.mocked(queueApi.updateJobConfigs).mock.calls[0]!;
    expect(configs[0]).toMatchObject({ filament_manufacturer: 'Acme', filament_type: 'PLA', filament_subtype: 'plus', filament_color: '#ff0000' });
    expect(Object.keys(configs[0]!).filter(k => /material|filament_id/.test(k))).toEqual([]);
  });

  it('an undefined ask stays undefined on save (null parts, not "any")', async () => {
    vi.mocked(queueApi.getJobDetails).mockResolvedValue({
      ...asked,
      printer_configs: [{ ...asked.printer_configs[0]!, filament_manufacturer: null, filament_type: null, filament_subtype: null, filament_color: null }],
    });
    const user = userEvent.setup();
    renderEditJob();
    const saveBtn = await screen.findByRole('button', { name: /Save & re-queue/i });
    await waitFor(() => expect(saveBtn).not.toBeDisabled());
    await user.click(saveBtn);
    await waitFor(() => expect(vi.mocked(queueApi.updateJobConfigs)).toHaveBeenCalled());
    expect(vi.mocked(queueApi.updateJobConfigs).mock.calls[0]![1][0]).toMatchObject({
      filament_manufacturer: null, filament_type: null, filament_subtype: null, filament_color: null,
    });
  });
});

describe('EditJobScreen — make/model targets', () => {
  const targetJob: queueApi.ApiJobDetails = {
    ...JOB_WITH_TOOL2,
    model_targets: [{
      model_uuid: 'model-u1', model_label: 'Snapmaker U1', print_profile: '0.20mm Standard @U1', filament_profile: null,
      filament_manufacturer: 'Acme', filament_type: 'PLA', filament_subtype: 'silk', filament_color: null, filament_map: null,
    }],
    // The materialized row for the target must not come back as an explicit printer pick.
    printer_configs: [{ ...JOB_WITH_TOOL2.printer_configs[0]!, tool_index: null, from_model_target: true, slice_failed: false }],
  };

  it('keeps the target as a target on save instead of freezing it into explicit printers', async () => {
    vi.mocked(queueApi.getJobDetails).mockResolvedValue(targetJob);
    const user = userEvent.setup();
    renderEditJob();

    const saveBtn = await screen.findByRole('button', { name: /Save & re-queue/i });
    await waitFor(() => expect(saveBtn).not.toBeDisabled());
    await user.click(saveBtn);

    await waitFor(() => expect(vi.mocked(queueApi.updateJobConfigs)).toHaveBeenCalled());
    const [, configs, , targets] = vi.mocked(queueApi.updateJobConfigs).mock.calls[0]!;
    expect(configs).toEqual([]);
    expect(targets).toEqual([{
      model_uuid: 'model-u1', print_profile: '0.20mm Standard @U1', filament_profile: null,
      filament_manufacturer: 'Acme', filament_type: 'PLA', filament_subtype: 'silk', filament_color: null,   // the stored tuple comes back unchanged
    }]);
  });
});

describe('EditJobScreen — pre-sliced .gcode.3mf archive (BIZ-190)', () => {
  it('treats the archive as pre-sliced: gcode warning shown, no print-profile choice', async () => {
    localStorage.clear();
    vi.mocked(queueApi.getJobDetails).mockResolvedValue({
      ...JOB_WITH_TOOL2,
      file: { id: asFileId(10), original_filename: 'part.gcode.3mf' },
      printer_configs: [{ ...JOB_WITH_TOOL2.printer_configs[0]!, print_profile: '', slice_failed: false }],
    });
    renderEditJob();

    expect(await screen.findByTestId('gcode-warning')).toBeTruthy();
    expect(screen.queryByTestId('print-profile-select')).toBeNull();
  });
});


it('shows the stored failing filament row and saves its correction as an unresolved map', async () => {
  vi.mocked(queueApi.getModelFilaments).mockResolvedValue([{ index: 1, type: 'ABS', color: '#123456' }]);
  vi.mocked(queueApi.getJobDetails).mockResolvedValue({
    ...JOB_WITH_TOOL2, unmatched_filaments: { '3': [1] },
    printer_configs: [{ ...JOB_WITH_TOOL2.printer_configs[0]!, tool_index: null, filament_profile: null,
      filament_map: [{ model_filament: 1, tool_index: null, filament_manufacturer: null, filament_type: 'ABS', filament_subtype: 'any', filament_color: null }] }],
  });
  const user = userEvent.setup();
  renderEditJob();
  expect(await screen.findByTestId('map-unmatched-1')).toBeVisible();
  await user.selectOptions(screen.getByTestId('map-ask-1-type'), 'PLA');
  expect(screen.queryByTestId('map-unmatched-1')).toBeNull();
  await user.click(screen.getByRole('button', { name: /Save & re-queue/i }));
  await waitFor(() => expect(queueApi.updateJobConfigs).toHaveBeenCalled());
  expect(vi.mocked(queueApi.updateJobConfigs).mock.calls[0]![1][0]!.filament_map).toEqual([
    { model_filament: 1, tool_index: null, filament_manufacturer: null, filament_type: 'PLA', filament_subtype: 'any', filament_color: null },
  ]);
});
