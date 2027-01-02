import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { thumbSrcs } from '../test/printerThumbs';
import { render, screen, waitFor, within, fireEvent } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Routes, Route } from 'react-router-dom';
import { JobDetailScreen } from './JobDetailScreen';
import * as queueApi from '../api/queue';
import * as fleetApi from '../api/fleet';
import type { Printer } from '../data/types';
import { apiJobDetails, apiJobOut, apiJobPrinterConfig, lowStockWarning } from '../test/apiFixtures';
import { asFileId, asJobId, asPrinterId, asProjectId } from '../api/ids';

vi.mock('../api/fleet', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/fleet')>()),
  useFleetData: vi.fn(() => [[], vi.fn(), { status: 'ready', error: null }]),
}));

vi.mock('../api/queue', async (importOriginal) => {
  const actual = await importOriginal<typeof queueApi>();
  return {
    ...actual,
    getJobDetails: vi.fn(),
    cancelJob: vi.fn(),
    unblockJob: vi.fn(),
    completeJobManually: vi.fn(),
    setJobSchedule: vi.fn(),
    releaseWarningHold: vi.fn(),
    setJobName: vi.fn(),
    reprintJob: vi.fn(),
  };
});

const BASE_JOB = apiJobDetails({
  id: asJobId(5),
  uploaded_file_id: asFileId(10),
  plate_number: 1,
  order_id: null,
  assigned_printer_id: null,
  queue_position: 1,
  status: 'queued',
  overrides: null,
  block_reason: null,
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
      filament_profile: 'PLA @U1',
      filament_manufacturer: 'Acme',
      filament_type: 'PLA',
      filament_subtype: 'silk',
      filament_color: '#000000',
      tool_index: 0,
      from_model_target: false,
      slice_failed: false,
      slice_error: null,
      low_stock_warning: null,
    }),
  ],
});

function renderJobDetail(jobId = 5) {
  return render(
    <MemoryRouter initialEntries={[`/jobs/${jobId}`]}>
      <Routes>
        <Route path="/jobs/:id" element={<JobDetailScreen />} />
      </Routes>
    </MemoryRouter>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
});

describe('JobDetailScreen — low_stock_warning', () => {
  it('shows a job whose printer is paused as paused, with the reason', async () => {
    vi.mocked(fleetApi.useFleetData).mockReturnValue([
      [{ id: '2', status: 'paused', statusReason: 'T0: Tangle' } as Printer], vi.fn(), { status: 'ready', error: null }]);
    vi.mocked(queueApi.getJobDetails).mockResolvedValue({
      ...BASE_JOB, status: 'printing',
      assigned_printer: { id: asPrinterId(2), name: 'lava', printer_type: 'snapmaker_extended' },
    });
    renderJobDetail();
    expect(await screen.findByText('Paused: T0: Tangle')).toBeInTheDocument();
    expect(screen.queryByText('Printing')).toBeNull();
    expect(thumbSrcs()).toEqual(['/api/v1/printers/2/image', '/api/v1/printers/3/image']);       // paused: the head stands still; then the config card
  });

  it('moves the printer picture while its printer prints', async () => {
    vi.mocked(fleetApi.useFleetData).mockReturnValue([[{ id: '2', status: 'printing' } as Printer], vi.fn(), { status: 'ready', error: null }]);
    vi.mocked(queueApi.getJobDetails).mockResolvedValue({
      ...BASE_JOB, status: 'printing', printer_configs: [],
      assigned_printer: { id: asPrinterId(2), name: 'lava', printer_type: 'snapmaker_extended' },
    });
    renderJobDetail();
    await screen.findByText('lava');
    expect(thumbSrcs()).toEqual(['/api/v1/printers/2/image?animated=true']);
  });

  it('shows the low-stock warning on the printer config card when present', async () => {
    const job: queueApi.ApiJobDetails = {
      ...BASE_JOB,
      printer_configs: [
        {
          ...BASE_JOB.printer_configs[0]!,
          low_stock_warning: lowStockWarning({
            spool_id: 12,
            spool_label: 'Black PLA #12',
            remaining_g: 220,
            needed_g: 340,
            message: 'project needs ~340g PLA, spool Black PLA #12 has ~220g remaining',
          }),
        },
      ],
    };
    vi.mocked(queueApi.getJobDetails).mockResolvedValue(job);

    renderJobDetail();

    expect(await screen.findByText(/Low filament/i)).toBeTruthy();
    expect(
      await screen.findByText('project needs ~340g PLA, spool Black PLA #12 has ~220g remaining'),
    ).toBeTruthy();
  });

  it('does not show a low-stock warning when low_stock_warning is null', async () => {
    vi.mocked(queueApi.getJobDetails).mockResolvedValue(BASE_JOB);

    renderJobDetail();

    // Wait for the printer config card to render first
    await screen.findByText('U1');
    expect(screen.queryByText(/Low filament/i)).toBeNull();
  });
});

describe('JobDetailScreen — slicer warnings', () => {
  it('shows what the slicer warned about', async () => {
    vi.mocked(queueApi.getJobDetails).mockResolvedValue({ ...BASE_JOB, slice_warnings: ['Broken mesh: repaired automatically.'] });
    renderJobDetail();
    expect(await screen.findByText('Slicer warning: Broken mesh: repaired automatically.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /print anyway/i })).toBeNull();
  });

  it('releases a held job', async () => {
    const held = { ...BASE_JOB, status: 'sliced' as const, warning_held: true, slice_warnings: ['Broken mesh.'] };
    vi.mocked(queueApi.getJobDetails).mockResolvedValue(held);
    vi.mocked(queueApi.releaseWarningHold).mockResolvedValue(apiJobOut({ id: held.id, status: 'sliced', warning_held: false }));
    renderJobDetail();
    expect(await screen.findByRole('button', { name: /remove from queue/i })).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: /print anyway/i }));
    await waitFor(() => expect(screen.queryByRole('button', { name: /print anyway/i })).toBeNull());
    expect(queueApi.releaseWarningHold).toHaveBeenCalledWith(held.id);
  });
});

describe('JobDetailScreen — manual completion', () => {
  it('shows the button for a queued job', async () => {
    vi.mocked(queueApi.getJobDetails).mockResolvedValue({ ...BASE_JOB, status: 'queued' });
    renderJobDetail();
    expect(await screen.findByRole('button', { name: /mark as already completed/i })).toBeTruthy();
  });

  it('does not show the button for a completed job', async () => {
    vi.mocked(queueApi.getJobDetails).mockResolvedValue({ ...BASE_JOB, status: 'complete' });
    renderJobDetail();
    await screen.findByText(/part\.3mf/);
    expect(screen.queryByRole('button', { name: /mark as already completed/i })).toBeNull();
  });

  it('requires confirmation before calling the API', async () => {
    const user = userEvent.setup();
    vi.mocked(queueApi.getJobDetails).mockResolvedValue({ ...BASE_JOB, status: 'queued' });
    renderJobDetail();

    await user.click(await screen.findByRole('button', { name: /mark as already completed/i }));
    expect(queueApi.completeJobManually).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: /^confirm$/i })).toBeTruthy();
  });

  it('pre-selects the single eligible printer and calls the API on confirm', async () => {
    const user = userEvent.setup();
    vi.mocked(queueApi.getJobDetails).mockResolvedValue({ ...BASE_JOB, status: 'queued' });
    vi.mocked(queueApi.completeJobManually).mockResolvedValue(apiJobOut({ ...BASE_JOB, status: 'complete' }));
    renderJobDetail();

    await user.click(await screen.findByRole('button', { name: /mark as already completed/i }));
    await user.click(screen.getByRole('button', { name: /^confirm$/i }));

    // completeJobManually is called, then handleCompleteManually awaits a
    // getJobDetails() refresh before the confirm panel closes — wait for that
    // full chain to settle rather than asserting immediately after the click.
    await waitFor(() => {
      expect(queueApi.completeJobManually).toHaveBeenCalledWith(5, 3); // job id 5, the sole printer_configs entry (printer_id 3)
    });
  });

  it('shows a printer picker when more than one config exists', async () => {
    const user = userEvent.setup();
    const job: queueApi.ApiJobDetails = {
      ...BASE_JOB,
      status: 'queued',
      printer_configs: [
        { ...BASE_JOB.printer_configs[0]!, printer_id: asPrinterId(3), printer_name: 'U1' },
        { ...BASE_JOB.printer_configs[0]!, printer_id: asPrinterId(4), printer_name: 'U2' },
      ],
    };
    vi.mocked(queueApi.getJobDetails).mockResolvedValue(job);
    renderJobDetail();

    await user.click(await screen.findByRole('button', { name: /mark as already completed/i }));

    // "U1"/"U2" also appear in the pre-existing eligible-printers card list, so
    // scope the assertion to the select's own options rather than the whole page.
    const select = screen.getByRole<HTMLSelectElement>('combobox');
    const optionLabels = Array.from(select.options).map(o => o.textContent);
    expect(optionLabels).toContain('U1');
    expect(optionLabels).toContain('U2');
  });

  it('shows an error message when the API call fails', async () => {
    const user = userEvent.setup();
    vi.mocked(queueApi.getJobDetails).mockResolvedValue({ ...BASE_JOB, status: 'queued' });
    vi.mocked(queueApi.completeJobManually).mockRejectedValue(new Error('500 slice error'));
    renderJobDetail();

    await user.click(await screen.findByRole('button', { name: /mark as already completed/i }));
    await user.click(screen.getByRole('button', { name: /^confirm$/i }));

    expect(await screen.findByText(/500 slice error/i)).toBeTruthy();
  });
});

describe('JobDetailScreen — scheduled start', () => {
  it('shows the saved start time and sends a UTC instant when changed', async () => {
    const user = userEvent.setup();
    vi.mocked(queueApi.getJobDetails).mockResolvedValue({ ...BASE_JOB, not_before: '2030-01-01T22:00:00+00:00' });
    vi.mocked(queueApi.setJobSchedule).mockResolvedValue({ ...BASE_JOB, not_before: '2030-02-03T04:05:00.000Z' });
    renderJobDetail();

    const input = await screen.findByLabelText<HTMLInputElement>('Earliest start');
    expect(input.value).not.toBe('');
    fireEvent.change(input, { target: { value: '2030-02-03T04:05' } });
    await user.click(within(screen.getByTestId('start-time-card')).getByRole('button', { name: 'Save' }));

    await waitFor(() => expect(queueApi.setJobSchedule).toHaveBeenCalledTimes(1));
    const [id, sent] = vi.mocked(queueApi.setJobSchedule).mock.calls[0]!;
    expect(id).toBe(5);
    expect(sent).toBe(new Date('2030-02-03T04:05').toISOString());     // local wall time → UTC
  });

  it('"Start as soon as possible" clears the start time', async () => {
    const user = userEvent.setup();
    vi.mocked(queueApi.getJobDetails).mockResolvedValue({ ...BASE_JOB, not_before: '2030-01-01T22:00:00+00:00' });
    vi.mocked(queueApi.setJobSchedule).mockResolvedValue({ ...BASE_JOB, not_before: null });
    renderJobDetail();

    await user.click(await screen.findByRole('button', { name: /start as soon as possible/i }));

    await waitFor(() => expect(queueApi.setJobSchedule).toHaveBeenCalledWith(5, null));
    expect((screen.getByLabelText<HTMLInputElement>('Earliest start')).value).toBe('');
    expect(screen.queryByRole('button', { name: /start as soon as possible/i })).toBeNull();
  });

  it('shows a failed save inline and keeps the page', async () => {
    const user = userEvent.setup();
    vi.mocked(queueApi.getJobDetails).mockResolvedValue(BASE_JOB);
    vi.mocked(queueApi.setJobSchedule).mockRejectedValue(new Error('Job is printing; only queued or blocked jobs can be rescheduled'));
    renderJobDetail();

    fireEvent.change(await screen.findByLabelText('Earliest start'), { target: { value: '2030-02-03T04:05' } });
    await user.click(within(screen.getByTestId('start-time-card')).getByRole('button', { name: 'Save' }));

    expect((await screen.findByRole('alert')).textContent).toMatch(/only queued or blocked/);
    expect(screen.getByLabelText('Earliest start')).toBeTruthy();          // page still there
  });

  it('is not offered once the job has started', async () => {
    vi.mocked(queueApi.getJobDetails).mockResolvedValue({ ...BASE_JOB, status: 'printing' });
    renderJobDetail();
    await screen.findByText(/part\.3mf/);
    expect(screen.queryByTestId('start-time-card')).toBeNull();
  });
});

describe('JobDetailScreen — why a printer does not match', () => {
  const withMatch = (filament_match: queueApi.ApiJobPrinterConfig['filament_match']): queueApi.ApiJobDetails => ({
    ...BASE_JOB, printer_configs: [{ ...BASE_JOB.printer_configs[0]!, filament_match }],
  });

  it('lists every reason under the printer when the loaded filament does not satisfy the ask, and says the ask in full', async () => {
    vi.mocked(queueApi.getJobDetails).mockResolvedValue(withMatch({
      eligible: false, slots: [], reasons: ['T0: Acme PLA standard #FF0000; wanted Acme PLA silk #000000', 'T1 is empty'],
    }));
    renderJobDetail();

    const box = await screen.findByTestId('filament-match-reasons');
    expect(within(box).getByText("Filament doesn't match")).toBeTruthy();
    expect(within(box).getByText('T0: Acme PLA standard #FF0000; wanted Acme PLA silk #000000')).toBeTruthy();
    expect(within(box).getByText('T1 is empty')).toBeTruthy();
    expect(screen.getByText('Acme PLA silk #000000')).toBeTruthy();                       // the ask, as a tuple
  });

  it('shows nothing extra for a printer that matches (or an older server that sends no match)', async () => {
    vi.mocked(queueApi.getJobDetails).mockResolvedValue(withMatch({ eligible: true, slots: [0], reasons: [] }));
    renderJobDetail();
    await screen.findByText('U1');
    expect(screen.queryByTestId('filament-match-reasons')).toBeNull();
  });

  it('an undefined ask reads "Any loaded filament"', async () => {
    vi.mocked(queueApi.getJobDetails).mockResolvedValue({
      ...BASE_JOB, printer_configs: [{ ...BASE_JOB.printer_configs[0]!, filament_manufacturer: null, filament_type: null, filament_subtype: null, filament_color: null }],
    });
    renderJobDetail();
    expect(await screen.findByText('Any loaded filament')).toBeTruthy();
  });
});

describe('JobDetailScreen — make/model targets', () => {
  it('lists the models any printer of which may take the job, and says when none exists yet', async () => {
    vi.mocked(queueApi.getJobDetails).mockResolvedValue({
      ...BASE_JOB,
      printer_configs: [],
      model_targets: [{
        model_uuid: 'model-p1s', model_label: 'Bambu Lab P1S', print_profile: '0.20mm', filament_profile: null,
        filament_manufacturer: null, filament_type: 'PLA', filament_subtype: 'any', filament_color: null, filament_map: null,
      }],
    });

    renderJobDetail();

    const card = await screen.findByTestId('model-targets');
    expect(card.textContent).toContain('Bambu Lab P1S');
    expect(card.textContent).toMatch(/No printer of this model is set up yet/);
  });
});

describe('JobDetailScreen — slicing cache (BIZ-194)', () => {
  it('says a model job is saved once sliced, with markers and the debug block, and no checkbox', async () => {
    vi.mocked(queueApi.getJobDetails).mockResolvedValue({
      ...BASE_JOB, status: 'queued', save_slice: true,
      slice_cache_info: { decision: 'miss', reason: 'no_version', cache_key: 'feedbeef', policy: 'use_latest' },
    });
    renderJobDetail();

    expect(await screen.findByText(/saved to the job history once it is sliced/)).toBeTruthy();
    expect(screen.queryByRole('checkbox', { name: /save sliced gcode/i })).toBeNull();
    expect(within(screen.getByTestId('slice-cache-markers')).getByText('Saving gcode')).toBeTruthy();
    expect(screen.getByTestId('slice-cache-debug').textContent).toContain('feedbeef');
  });

  it('saving a sliced job now updates the page', async () => {
    vi.mocked(queueApi.getJobDetails).mockResolvedValue({ ...BASE_JOB, status: 'printing', save_slice: true });
    const patch = vi.spyOn(queueApi, 'setJobSaveSlice').mockResolvedValue({
      ...BASE_JOB, status: 'printing', save_slice: true,
      slice_cache_info: { save: { outcome: 'saved', sliced_version_id: null, cache_key: 'k', file_id: null, error: null, at: 't' } },
    });
    renderJobDetail();

    await userEvent.click(await screen.findByRole('button', { name: 'Save gcode now' }));

    expect(patch).toHaveBeenCalledWith(BASE_JOB.id, true, null);
    expect(await screen.findByText('Sliced gcode saved to the job history.')).toBeTruthy();
    expect(within(screen.getByTestId('slice-cache-markers')).getByText('Gcode saved to job history')).toBeTruthy();
  });

  it('hides the save option for a pre-sliced file', async () => {
    vi.mocked(queueApi.getJobDetails).mockResolvedValue({
      ...BASE_JOB, status: 'queued', file: { id: asFileId(10), original_filename: 'part.gcode.3mf' },
    });
    renderJobDetail();
    await screen.findByText(/part\.gcode\.3mf/);
    expect(screen.queryByTestId('save-slice-control')).toBeNull();
  });
});

describe('JobDetailScreen — project link', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('shows the linked project name and unlinks it', async () => {
    const { stubFetch } = await import('../test/fetchStub');
    const api = stubFetch({
      'GET /api/v1/projects/3': { id: 3, name: 'Bracket run', stage: 'queued' },
      'PATCH /api/v1/jobs/5/project': { ...BASE_JOB, project_id: null },
    });
    vi.mocked(queueApi.getJobDetails)
      .mockResolvedValueOnce({ ...BASE_JOB, project_id: asProjectId(3), project_plate_number: 2, project_plate_count: 3 })
      .mockResolvedValue(BASE_JOB);                                  // the read after unlinking: no project, no place

    renderJobDetail();

    expect(await screen.findByText('Bracket run')).toBeTruthy();
    expect(screen.getByText(/Plate 2 of 3/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Unlink' }));
    expect(await screen.findByText('Link to project…')).toBeTruthy();
    await waitFor(() => expect(screen.queryByText(/Plate 2 of 3/)).toBeNull());
    expect(api.to('PATCH', '/api/v1/jobs/5/project')[0]!.body).toEqual({ project_id: null });
  });
});

describe('JobDetailScreen — plate closeout snapshot (BIZ-404)', () => {
  it('shows the saved plate image when the closeout recorded a failure', async () => {
    vi.mocked(queueApi.getJobDetails).mockResolvedValue({ ...BASE_JOB, status: 'complete',
      plate_closeout: { objects: {}, whole_plate_failed: true, snapshot: true, at: 't' } });
    renderJobDetail();
    const img = await screen.findByRole('img', { name: /Plate snapshot/ });
    expect(img.getAttribute('src')).toBe('/api/v1/jobs/5/closeout/snapshot');
  });

  it('shows no image when the closeout saved none', async () => {
    vi.mocked(queueApi.getJobDetails).mockResolvedValue({ ...BASE_JOB, status: 'complete',
      plate_closeout: { objects: {}, whole_plate_failed: false, snapshot: false, at: 't' } });
    renderJobDetail();
    await screen.findByText(/part\.3mf/);
    expect(screen.queryByRole('img', { name: /Plate snapshot/ })).toBeNull();
  });
});

describe('JobDetailScreen — name and reprint', () => {
  const form = () => screen.getByRole('textbox', { name: 'Job name' }).closest('form') as HTMLElement;

  it('renames the job, and saving it empty goes back to the plate number', async () => {
    vi.mocked(queueApi.getJobDetails).mockResolvedValue(BASE_JOB);
    vi.mocked(queueApi.setJobName).mockImplementation((_id, name) => Promise.resolve(apiJobOut({ id: asJobId(5), name })));
    const user = userEvent.setup();
    renderJobDetail();

    await user.click(await screen.findByRole('button', { name: 'Rename' }));
    await user.type(screen.getByRole('textbox', { name: 'Job name' }), '  Cake topper v2 ');
    await user.click(within(form()).getByRole('button', { name: 'Save' }));

    expect(queueApi.setJobName).toHaveBeenLastCalledWith(5, 'Cake topper v2');
    expect(await screen.findByText(/Cake topper v2/)).toBeTruthy();

    await user.click(screen.getByRole('button', { name: 'Rename' }));
    await user.clear(screen.getByRole('textbox', { name: 'Job name' }));
    await user.click(within(form()).getByRole('button', { name: 'Save' }));

    expect(queueApi.setJobName).toHaveBeenLastCalledWith(5, null);
    expect(await screen.findByText(/Plate 1/)).toBeTruthy();
  });

  it('reprints a finished job without a project', async () => {
    vi.mocked(queueApi.getJobDetails).mockResolvedValue({ ...BASE_JOB, status: 'complete', project_id: null });
    vi.mocked(queueApi.reprintJob).mockResolvedValue(apiJobOut({ id: asJobId(9) }));
    const user = userEvent.setup();
    renderJobDetail();

    await user.click(await screen.findByRole('button', { name: /Reprint/ }));
    await user.click(screen.getByRole('button', { name: 'Add to queue' }));

    expect(queueApi.reprintJob).toHaveBeenCalledWith(5);
    await waitFor(() => expect(queueApi.getJobDetails).toHaveBeenLastCalledWith(9));
  });

  it.each([['queued', null], ['complete', asProjectId(4)]] as const)('offers no reprint for a %s job (project %s)', async (status, project_id) => {
    vi.mocked(queueApi.getJobDetails).mockResolvedValue({ ...BASE_JOB, status, project_id });
    renderJobDetail();

    await screen.findByRole('button', { name: 'Rename' });
    expect(screen.queryByRole('button', { name: /Reprint/ })).toBeNull();
  });
});

describe('JobDetailScreen - a failed action', () => {
  it('says what failed above the job instead of replacing the page', async () => {
    vi.mocked(queueApi.getJobDetails).mockResolvedValue({ ...BASE_JOB, status: 'blocked' });
    vi.mocked(queueApi.unblockJob).mockRejectedValue(new Error('409 busy'));
    renderJobDetail();
    await userEvent.click(await screen.findByRole('button', { name: /unblock/i }));
    expect(await screen.findByText(/Unblock failed: 409 busy/)).toBeTruthy();
    expect(screen.getByText('Job #5')).toBeTruthy();
  });
});
