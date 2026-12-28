import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { QueueScreen } from './QueueScreen';
import type { ApiJob } from '../api/queue';

// Mock the queue API module
vi.mock('../api/queue', () => ({
  useQueue: vi.fn(() => ({ jobs: [], refetch: vi.fn() })),
  useFilePlates: vi.fn(() => ({ getPlate: () => null, getFileName: () => null })),
  cancelJob: vi.fn(),
  unblockJob: vi.fn(),
  reorderJob: vi.fn(),
  getSliceFailures: vi.fn(() => Promise.resolve([])),
  getJobDetails: vi.fn(() => Promise.resolve({ printer_configs: [] })),
  verifySlice: vi.fn(),
  setJobProject: vi.fn(),
  plateThumbnailUrl: vi.fn(() => null),
  getQueuePools: vi.fn(() => Promise.resolve([])),
  listJobHistory: vi.fn(() => Promise.resolve([])),
  getJobPlateResults: vi.fn(),
  reportJobResults: vi.fn(),
}));

vi.mock('../api/projects', () => ({
  useProjects: vi.fn(() => ({ projects: [], refetch: vi.fn() })),
}));

vi.mock('../api/fleet', () => ({
  useFleetData: vi.fn(() => [[], vi.fn()]),
}));

import * as queueApi from '../api/queue';
import * as fleetApi from '../api/fleet';
import * as projectsApi from '../api/projects';
import { apiJobOut, lowStockWarning } from '../test/apiFixtures';
import { asFileId, asGroupId, asJobId, asPrinterId, asProjectId, asSlicedVersionId } from '../api/ids';
import type { PrinterId } from '../api/ids';

const nullEstimate = {
  actual_filament_grams: null, actual_seconds: null, actual_filament_breakdown: null,
  deduction_skipped: null, estimate_status: null, estimate_seconds: null,
  estimate_filament_grams: null, estimate_filament_breakdown: null, estimate_preset_label: null,
  materials: [] as string[], eligible_printers: [] as Array<{ id: PrinterId; name: string }>, model_targets: [] as ApiJob['model_targets'],
  low_stock_warning: null, filament_cost: null, not_before: null, project_id: null,
  save_slice: false, save_slice_name: null, allow_cached_slice: false, sliced_version_id: null, slice_cache_info: null,
  pool_group_id: null,
};

const mockJobs: ApiJob[] = [
  {
    id: asJobId(1), uploaded_file_id: asFileId(10), plate_number: 1,
    order_id: null, assigned_printer_id: asPrinterId(2),
    queue_position: 1.0, status: 'printing', overrides: null, block_reason: null,
    created_at: '2026-05-27T00:00:00Z', updated_at: '2026-05-27T00:00:00Z',
    ...nullEstimate,
  },
  {
    id: asJobId(2), uploaded_file_id: asFileId(10), plate_number: 2,
    order_id: null, assigned_printer_id: null,
    queue_position: 2.0, status: 'queued', overrides: null, block_reason: null,
    created_at: '2026-05-27T00:00:00Z', updated_at: '2026-05-27T00:00:00Z',
    ...nullEstimate,
  },
];

const wrapper = ({ children }: { children: React.ReactNode }) => (
  <MemoryRouter>{children}</MemoryRouter>
);


function mockQueue(v: { jobs: queueApi.ApiJob[]; refetch: () => void }) {
  vi.mocked(queueApi.useQueue).mockReturnValue({ status: 'ready', error: null, ...v });
}

describe('QueueScreen', () => {
  beforeEach(() => {
    mockQueue({ jobs: mockJobs, refetch: vi.fn() });
    vi.mocked(queueApi.useFilePlates).mockReturnValue({ getPlate: () => null, getFileName: () => null });
  });

  it('shows the linked project name on a job card', () => {
    vi.mocked(projectsApi.useProjects).mockReturnValue({ projects: [{ id: 4, name: 'Bracket run' }], refetch: vi.fn() } as never);
    mockQueue({ jobs: [{ ...mockJobs[1]!, project_id: asProjectId(4) }, mockJobs[0]!], refetch: vi.fn() });
    render(<QueueScreen />, { wrapper });
    expect(screen.getAllByText('Bracket run')).toHaveLength(1);   // only the linked job's card
  });

  it('shows the slice estimate and the not-before time that /queue sends on a queued card', () => {
    const notBefore = new Date(Date.now() + 3 * 3600_000).toISOString();
    mockQueue({
      jobs: [{ ...mockJobs[1]!, estimate_status: 'done', estimate_seconds: 5400, estimate_filament_grams: 12.5, not_before: notBefore }],
      refetch: vi.fn(),
    });
    render(<QueueScreen />, { wrapper });
    expect(screen.getByText('EST. PRINT')).toBeTruthy();
    expect(screen.getAllByText('1h 30m').length).toBeGreaterThan(0);   // estimate_seconds 5400, not the plate metadata
    expect(screen.getByText('STARTS')).toBeTruthy();
    expect(screen.getByText(/^in \dh \dm$/)).toBeTruthy();
  });

  it('opens the job panel with a project control that refetches the queue after a change', async () => {
    const user = userEvent.setup();
    const refetch = vi.fn();
    const refetchProjects = vi.fn();
    vi.mocked(projectsApi.useProjects).mockReturnValue({ projects: [{ id: 4, name: 'Bracket run' }], refetch: refetchProjects } as never);
    mockQueue({ jobs: [{ ...mockJobs[1]!, project_id: asProjectId(4) }], refetch });
    vi.mocked(queueApi.setJobProject).mockResolvedValue(apiJobOut({ ...mockJobs[1]!, project_id: null }));
    render(<QueueScreen />, { wrapper });
    await user.click(screen.getByText('Plate 2'));
    await user.click(screen.getByRole('button', { name: 'Unlink' }));
    await vi.waitFor(() => expect(refetch).toHaveBeenCalled());
    expect(refetchProjects).toHaveBeenCalled();
    expect(queueApi.setJobProject).toHaveBeenCalledWith(2, null);
  });

  it('lists the print pools and labels a claimed plate with its pool (BIZ-362)', async () => {
    vi.mocked(projectsApi.useProjects).mockReturnValue({ projects: [{ id: 4, name: 'Bracket run' }], refetch: vi.fn() } as never);
    vi.mocked(queueApi.getQueuePools).mockResolvedValue([{ group_id: asGroupId(9), name: 'Brackets', project_id: asProjectId(4), project_name: 'Bracket run',
      queue_position: 3, done: 2, printing: 3, waiting: 4, left: 5, warning: 'Brackets: no eligible printer can take the remaining parts' }]);
    mockQueue({ jobs: [{ ...mockJobs[1]!, project_id: asProjectId(4), pool_group_id: asGroupId(9) }], refetch: vi.fn() });
    render(<QueueScreen />, { wrapper });
    const row = await screen.findByTestId('queue-pool-9');
    expect(row.textContent).toContain('2 done · 3 printing · 4 waiting · 5 not on a plate');
    expect(row.textContent).toContain('no eligible printer');
    expect(await screen.findByText(/Bracket run · pool Brackets/)).toBeTruthy();
  });

  it('shows no pools card when there are no pools', async () => {
    vi.mocked(queueApi.getQueuePools).mockResolvedValue([]);
    render(<QueueScreen />, { wrapper });
    await vi.waitFor(() => expect(queueApi.getQueuePools).toHaveBeenCalled());
    expect(screen.queryByTestId('queue-pools')).toBeNull();
  });

  it('renders summary stats', () => {
    render(<QueueScreen />, { wrapper });
    expect(screen.getByText(/In progress/i)).toBeTruthy();
    expect(screen.getByText(/In queue/i)).toBeTruthy();
  });

  it('shows job cards for queued and printing jobs', () => {
    render(<QueueScreen />, { wrapper });
    // Should show two job cards (Plate 1 printing, Plate 2 queued)
    expect(screen.getAllByText(/Plate \d/i).length).toBeGreaterThan(0);
  });

  it('filter chips show only the matching jobs', async () => {
    const user = userEvent.setup();
    render(<QueueScreen />, { wrapper });
    expect(screen.getAllByText(/^Plate \d$/)).toHaveLength(2);                 // "All": the printing job and the queued one

    await user.click(screen.getByRole('button', { name: 'Queued' }));
    expect(screen.getAllByText(/^Plate \d$/).map(e => e.textContent)).toEqual(['Plate 2']);
    expect(screen.queryByText(/^Active$/)).toBeNull();                          // the Active chip steps aside

    await user.click(screen.getByRole('button', { name: /^Done/ }));
    expect(screen.queryAllByText(/^Plate \d$/)).toHaveLength(0);
    expect(await screen.findByText(/Nothing here/i)).toBeTruthy();

    await user.click(screen.getByRole('button', { name: /^All/ }));
    expect(screen.getAllByText(/^Plate \d$/)).toHaveLength(2);
    await user.click(screen.getByRole('button', { name: 'Active' }));
    expect(screen.getAllByText(/^Plate \d$/).map(e => e.textContent)).toEqual(['Plate 1']);
  });

  it('marks jobs whose gcode is being saved or that print a cached, stale version (BIZ-194)', () => {
    mockQueue({ jobs: [
      { ...mockJobs[1]!, save_slice: true },
      { ...mockJobs[1]!, id: asJobId(3), plate_number: 3, sliced_version_id: asSlicedVersionId(4),
        slice_cache_info: { decision: 'hit', stale: true, stale_reasons: ['slicer_version_changed'] } },
    ], refetch: vi.fn() });
    render(<QueueScreen />, { wrapper });
    expect(screen.getByText('Saving gcode')).toBeTruthy();
    expect(screen.getByText('Used cached gcode')).toBeTruthy();
    expect(screen.getByText('Stale: OrcaSlicer updated')).toBeTruthy();
  });

  it('renders empty state when no jobs', () => {
    mockQueue({ jobs: [], refetch: vi.fn() });
    render(<QueueScreen />, { wrapper });
    expect(screen.getByText(/Nothing here/i)).toBeTruthy();
  });

  it.each([
    ['Plate 1', 1],
    ['Plate 2', 2],
  ])('the remove button in the %s panel cancels job %i and only that job', async (plate, id) => {
    const user = userEvent.setup();
    vi.mocked(queueApi.cancelJob).mockClear();
    vi.mocked(queueApi.cancelJob).mockResolvedValue(apiJobOut(mockJobs[id - 1]!));
    render(<QueueScreen />, { wrapper });

    await user.click(screen.getByText(plate));                                   // open that job's detail panel
    await user.click(screen.getByRole('button', { name: /remove from queue/i }));

    expect(vi.mocked(queueApi.cancelJob)).toHaveBeenCalledTimes(1);
    expect(vi.mocked(queueApi.cancelJob)).toHaveBeenCalledWith(id);
  });

  it('renders detailed error messages and category on failed job cards', () => {
    const failedJob: ApiJob = {
      id: asJobId(3),
      uploaded_file_id: asFileId(10),
      plate_number: 1,
      order_id: null,
      assigned_printer_id: null,
      queue_position: 3.0,
      status: 'failed',
      overrides: null,
      block_reason: 'Gcode upload failed: [WinError 10054] Connection reset',
      created_at: '2026-05-27T00:00:00Z',
      updated_at: '2026-05-27T00:00:00Z',
      ...nullEstimate,
    };
    mockQueue({ jobs: [failedJob], refetch: vi.fn() });

    render(<QueueScreen />, { wrapper });

    // Should render the categorized title "Upload Error"
    expect(screen.getByText('Upload Error')).toBeTruthy();
    // Should render the cleaned up error message
    expect(screen.getByText('[WinError 10054] Connection reset')).toBeTruthy();
  });

  it('renders blocked reason on blocked job cards', () => {
    const blockedJob: ApiJob = {
      id: asJobId(4),
      uploaded_file_id: asFileId(10),
      plate_number: 2,
      order_id: null,
      assigned_printer_id: null,
      queue_position: 4.0,
      status: 'blocked',
      overrides: null,
      block_reason: 'filament mismatch: PLA color #ff0000 not found',
      created_at: '2026-05-27T00:00:00Z',
      updated_at: '2026-05-27T00:00:00Z',
      ...nullEstimate,
    };
    mockQueue({ jobs: [blockedJob], refetch: vi.fn() });

    render(<QueueScreen />, { wrapper });

    // Should render the categorized title "Blocked / Waiting"
    expect(screen.getByText('Blocked / Waiting')).toBeTruthy();
    // Should render the blocked reason
    expect(screen.getByText('filament mismatch: PLA color #ff0000 not found')).toBeTruthy();
  });

  it('shows a sliced job waiting for a power slot (BIZ-412)', () => {
    const job = (id: number, waiting: string | null): ApiJob => ({
      id: asJobId(id), uploaded_file_id: asFileId(10), plate_number: 1, order_id: null, assigned_printer_id: null,
      queue_position: id, status: 'sliced', overrides: null, block_reason: null, waiting_reason: waiting,
      created_at: '2026-05-27T00:00:00Z', updated_at: '2026-05-27T00:00:00Z', ...nullEstimate,
    });
    mockQueue({ jobs: [job(5, 'Waiting for power slot'), job(6, null)], refetch: vi.fn() });
    render(<QueueScreen />, { wrapper });
    expect(screen.getAllByTestId('waiting-reason').map(e => e.textContent)).toEqual(['waiting for power slot']);
  });

  it('counts a sliced job parked for a printer as in the queue', async () => {
    const job = (id: number, status: 'sliced' | 'queued', pos: number): ApiJob => ({
      id: asJobId(id), uploaded_file_id: asFileId(10), plate_number: id, order_id: null, assigned_printer_id: null,
      queue_position: pos, status, overrides: null, block_reason: null,
      created_at: '2026-05-27T00:00:00Z', updated_at: '2026-05-27T00:00:00Z', ...nullEstimate,
    });
    mockQueue({ jobs: [job(6, 'queued', 2), job(5, 'sliced', 1)], refetch: vi.fn() });
    render(<QueueScreen />, { wrapper });
    expect(screen.getByText('In queue').parentElement!.textContent).toContain('2');
    await userEvent.click(screen.getByRole('button', { name: 'Queued' }));
    const text = document.body.textContent!;
    expect(text.indexOf('Plate 5')).toBeGreaterThan(-1);
    expect(text.indexOf('Plate 5')).toBeLessThan(text.indexOf('Plate 6'));                  // queue order, not "sliced last"
  });

  it('renders correct remaining print time for active jobs', () => {
    const activeJob: ApiJob = {
      id: asJobId(9),
      uploaded_file_id: asFileId(1),
      plate_number: 1,
      order_id: null,
      assigned_printer_id: asPrinterId(1),
      queue_position: 1.0,
      status: 'printing',
      overrides: null,
      block_reason: null,
      created_at: '2026-05-27T00:00:00Z',
      updated_at: '2026-05-27T00:00:00Z',
      ...nullEstimate,
    };
    mockQueue({ jobs: [activeJob], refetch: vi.fn() });

    // Mock printer 1 with 61 minutes remaining
    const mockPrinter = {
      id: '1',
      name: 'Barnabus',
      nickname: 'Barnabus',
      model: 'elegoo_centauri',
      badge: 'ELE',
      buildVolume: '',
      capabilities: [],
      chamber: false,
      status: 'printing' as const,
      progress: 15,
      timeRemaining: 61,
      timeElapsed: 10,
      layer: { now: 3, total: 120 },
      nozzleTemp: 220,
      bedTemp: 55,
      chamberTemp: null,
      material: { name: 'PLA', type: 'PLA', color: '#000000' },
      currentJobId: 'plate_1.gcode',
      accent: '#888888',
      fanModel: 100,
      fanAux: 69,
      fanBox: 100,
      bedTempTarget: 55,
      queueOn: true,
      awaitingPlateClear: false,
      noSnapshotsWhileIdle: false,
    };
    vi.mocked(fleetApi.useFleetData).mockReturnValue([[mockPrinter], vi.fn(), { status: 'ready', error: null }]);

    // Mock useFilePlates to return estimated_time = 0
    vi.mocked(queueApi.useFilePlates).mockReturnValue({
      getPlate: () => ({ plate_number: 1, thumbnail_path: null, estimated_time: 0, filament_g: 0 }),
      getFileName: () => null,
    });

    render(<QueueScreen />, { wrapper });

    // We expect the remaining time (61m = 1h 1m) to be rendered on the page
    expect(screen.getByText('1h 1m')).toBeTruthy();
  });

  it('shows filename on job card when available', () => {
    const queuedJob: ApiJob = {
      id: asJobId(5),
      uploaded_file_id: asFileId(20),
      plate_number: 1,
      order_id: null,
      assigned_printer_id: null,
      queue_position: 1.0,
      status: 'queued',
      overrides: null,
      block_reason: null,
      created_at: '2026-05-27T00:00:00Z',
      updated_at: '2026-05-27T00:00:00Z',
      ...nullEstimate,
    };
    mockQueue({ jobs: [queuedJob], refetch: vi.fn() });
    vi.mocked(queueApi.useFilePlates).mockReturnValue({
      getPlate: () => null,
      getFileName: () => 'my_model.3mf',
    });

    render(<QueueScreen />, { wrapper });

    expect(screen.getByText('my_model.3mf')).toBeTruthy();
   return Promise.resolve(); });

  it('blocked job appears in queued filter', async () => {
    const user = userEvent.setup();
    const blockedJob: ApiJob = {
      id: asJobId(6),
      uploaded_file_id: asFileId(10),
      plate_number: 3,
      order_id: null,
      assigned_printer_id: null,
      queue_position: 1.0,
      status: 'blocked',
      overrides: null,
      block_reason: 'no matching filament',
      created_at: '2026-05-27T00:00:00Z',
      updated_at: '2026-05-27T00:00:00Z',
      ...nullEstimate,
    };
    mockQueue({ jobs: [blockedJob], refetch: vi.fn() });

    render(<QueueScreen />, { wrapper });

    const queuedBtn = screen.getByRole('button', { name: /queued/i });
    await user.click(queuedBtn);

    // Plate 3 (blocked) should still be visible under "queued" filter
    expect(screen.getByText('Plate 3')).toBeTruthy();
  });

  it('failed chip appears when failed jobs exist', () => {
    const failedJob: ApiJob = {
      id: asJobId(7),
      uploaded_file_id: asFileId(10),
      plate_number: 1,
      order_id: null,
      assigned_printer_id: null,
      queue_position: 1.0,
      status: 'failed',
      overrides: null,
      block_reason: 'slicing failed: some error',
      created_at: '2026-05-27T00:00:00Z',
      updated_at: '2026-05-27T00:00:00Z',
      ...nullEstimate,
    };
    mockQueue({ jobs: [failedJob], refetch: vi.fn() });

    render(<QueueScreen />, { wrapper });

    expect(screen.getByRole('button', { name: /failed/i })).toBeTruthy();
  });

  it('reorder buttons appear for queued jobs in detail panel', async () => {
    const user = userEvent.setup();
    const queuedJob: ApiJob = {
      id: asJobId(8),
      uploaded_file_id: asFileId(10),
      plate_number: 2,
      order_id: null,
      assigned_printer_id: null,
      queue_position: 1.0,
      status: 'queued',
      overrides: null,
      block_reason: null,
      created_at: '2026-05-27T00:00:00Z',
      updated_at: '2026-05-27T00:00:00Z',
      ...nullEstimate,
    };
    mockQueue({ jobs: [queuedJob], refetch: vi.fn() });

    render(<QueueScreen />, { wrapper });

    // Click the job card to open the detail panel
    const cards = screen.getAllByText(/Plate \d/i);
    await user.click(cards[0]!);

    // Reorder buttons should be visible
    expect(screen.getByRole('button', { name: /front/i })).toBeTruthy();
    expect(screen.getByRole('button', { name: /up/i })).toBeTruthy();
    expect(screen.getByRole('button', { name: /down/i })).toBeTruthy();
    expect(screen.getByRole('button', { name: /back/i })).toBeTruthy();
  });

  it('shows a countdown for a job scheduled for later, and nothing once it is due', () => {
    const base: ApiJob = {
      id: asJobId(11), uploaded_file_id: asFileId(10), plate_number: 1, order_id: null, assigned_printer_id: null, queue_position: 1.0,
      status: 'queued', overrides: null, block_reason: null,
      created_at: '2026-05-27T00:00:00Z', updated_at: '2026-05-27T00:00:00Z', ...nullEstimate,
    };
    const inTwoHours = new Date(Date.now() + 2 * 3600_000 + 30_000).toISOString();
    mockQueue({ jobs: [{ ...base, not_before: inTwoHours }], refetch: vi.fn() });
    const { unmount } = render(<QueueScreen />, { wrapper });
    expect(screen.getByText('in 2h 1m')).toBeTruthy();
    unmount();

    mockQueue({
      jobs: [{ ...base, not_before: new Date(Date.now() - 60_000).toISOString() }], refetch: vi.fn() });
    render(<QueueScreen />, { wrapper });
    expect(screen.queryByText(/^in \d/)).toBeNull();
  });

  it('shows low-stock warning strip on job card when present', () => {
    const warnedJob: ApiJob = {
      id: asJobId(10),
      uploaded_file_id: asFileId(10),
      plate_number: 1,
      order_id: null,
      assigned_printer_id: null,
      queue_position: 1.0,
      status: 'queued',
      overrides: null,
      block_reason: null,
      created_at: '2026-05-27T00:00:00Z',
      updated_at: '2026-05-27T00:00:00Z',
      ...nullEstimate,
      low_stock_warning: lowStockWarning({
        spool_id: 12,
        spool_label: 'Black PLA #12',
        remaining_g: 220,
        needed_g: 340,
        message: 'project needs ~340g PLA, spool Black PLA #12 has ~220g remaining',
      }),
    };
    mockQueue({ jobs: [warnedJob], refetch: vi.fn() });

    render(<QueueScreen />, { wrapper });

    expect(screen.getByText(/Low filament/i)).toBeTruthy();
    expect(screen.getByText('project needs ~340g PLA, spool Black PLA #12 has ~220g remaining')).toBeTruthy();
  });

  it('does not show low-stock warning strip when low_stock_warning is null', () => {
    const okJob: ApiJob = {
      id: asJobId(11),
      uploaded_file_id: asFileId(10),
      plate_number: 1,
      order_id: null,
      assigned_printer_id: null,
      queue_position: 1.0,
      status: 'queued',
      overrides: null,
      block_reason: null,
      created_at: '2026-05-27T00:00:00Z',
      updated_at: '2026-05-27T00:00:00Z',
      ...nullEstimate,
    };
    mockQueue({ jobs: [okJob], refetch: vi.fn() });

    render(<QueueScreen />, { wrapper });

    expect(screen.queryByText(/Low filament/i)).toBeNull();
  });

  it('shows low-stock warning in job detail panel', async () => {
    const user = userEvent.setup();
    const warnedJob: ApiJob = {
      id: asJobId(12),
      uploaded_file_id: asFileId(10),
      plate_number: 1,
      order_id: null,
      assigned_printer_id: null,
      queue_position: 1.0,
      status: 'queued',
      overrides: null,
      block_reason: null,
      created_at: '2026-05-27T00:00:00Z',
      updated_at: '2026-05-27T00:00:00Z',
      ...nullEstimate,
      low_stock_warning: lowStockWarning({
        spool_id: 12,
        spool_label: 'Black PLA #12',
        remaining_g: 220,
        needed_g: 340,
        message: 'project needs ~340g PLA, spool Black PLA #12 has ~220g remaining',
      }),
    };
    mockQueue({ jobs: [warnedJob], refetch: vi.fn() });

    render(<QueueScreen />, { wrapper });

    const cards = screen.getAllByText(/Plate \d/i);
    await user.click(cards[0]!);

    // Message renders in both the card strip and the detail panel
    expect(screen.getAllByText('project needs ~340g PLA, spool Black PLA #12 has ~220g remaining').length).toBeGreaterThan(1);
  });
});


/** GET /queue leaves completed jobs out, so the Queue reads them from job history. */
describe('QueueScreen finished jobs', () => {
  const finishedJob = (id: number, over: Partial<queueApi.ApiHistoryJob> = {}) => ({
    ...apiJobOut({ ...mockJobs[1]!, id: asJobId(id), project_id: asProjectId(4), status: 'complete' }),
    name: `Tray ${id}`, outcome: null, project_item_quantities: { '11': 2 }, completed_at: '2026-05-28T10:00:00Z',
    file_name: 'tray.3mf', printer_name: 'lava', project_name: 'Screw drawer', ...over,
  }) as queueApi.ApiHistoryJob;

  beforeEach(() => {
    mockQueue({ jobs: [], refetch: vi.fn() });
    vi.mocked(queueApi.useFilePlates).mockReturnValue({ getPlate: () => null, getFileName: () => null });
    vi.mocked(queueApi.listJobHistory).mockReset();
  });

  it('asks for unreported prints above the queue, and drops one once its results are saved', async () => {
    const user = userEvent.setup();
    const refetch = vi.fn();
    mockQueue({ jobs: [], refetch });
    vi.mocked(queueApi.listJobHistory)
      .mockResolvedValueOnce([finishedJob(16), finishedJob(17, { outcome: 'reviewed' })])
      .mockResolvedValue([finishedJob(16, { outcome: 'reviewed' }), finishedJob(17, { outcome: 'reviewed' })]);
    vi.mocked(queueApi.getJobPlateResults).mockResolvedValue({
      job_id: asJobId(16), project_id: asProjectId(4), test_print_waiver_id: null, print_failed: false, project_job: true,
      parts: [], bed: { width: 200, depth: 200, origin: { x: 0, y: 0 } }, objects: [],
    });
    vi.mocked(queueApi.reportJobResults).mockResolvedValue({ ok: true, requeued_job_ids: [], held: [] });
    render(<QueueScreen />, { wrapper });

    const section = await screen.findByRole('region', { name: 'Results to report' });
    expect(section.textContent).toContain('1 print to report');
    expect(section.textContent).toContain('Screw drawer · tray.3mf · lava');
    expect(screen.queryByText('Tray 17')).toBeNull();                       // already reported
    expect(screen.queryByText(/Nothing here/i)).toBeNull();

    await user.click(screen.getByRole('button', { name: 'Report results' }));
    await user.click(await screen.findByRole('button', { name: 'Save results' }));

    expect(queueApi.reportJobResults).toHaveBeenCalledWith(16, { objects: [], whole_plate_failed: false });
    await vi.waitFor(() => expect(screen.queryByRole('region', { name: 'Results to report' })).toBeNull());
    expect(refetch).toHaveBeenCalled();                                     // failed parts come back as new queue jobs
  });

  it('lists every completed job under Done, with what is known about its results', async () => {
    const user = userEvent.setup();
    vi.mocked(queueApi.listJobHistory).mockResolvedValue([
      finishedJob(16), finishedJob(17, { outcome: 'reviewed' }), finishedJob(18, { outcome: 'assumed_good' }),
      finishedJob(19, { project_id: null, project_item_quantities: null }),
      finishedJob(20, { status: 'failed', assigned_printer_id: asPrinterId(2) }),
    ]);
    render(<QueueScreen />, { wrapper });
    await screen.findByText('2 prints to report');                          // 16 and the failed 20

    await user.click(screen.getByRole('button', { name: 'Done 4' }));
    const card = (id: number) => within(screen.getByTestId(`finished-job-${id}`));
    expect(card(16).getByRole('button', { name: 'Report results' })).toBeTruthy();
    expect(card(17).getByText(/Reviewed/)).toBeTruthy();
    expect(card(18).getByRole('button', { name: 'Change' })).toBeTruthy();
    expect(card(19).queryByRole('button')).toBeNull();                       // no parts to count
    expect(screen.queryByTestId('finished-job-20')).toBeNull();             // failed, not done
    expect(queueApi.listJobHistory).toHaveBeenCalledWith(100, 'complete,failed');
  });

  it('rereads finished jobs when a job leaves the queue', async () => {
    vi.mocked(queueApi.listJobHistory).mockResolvedValueOnce([]).mockResolvedValue([finishedJob(16)]);
    mockQueue({ jobs: [{ ...mockJobs[0]!, id: asJobId(16) }], refetch: vi.fn() });
    const view = render(<QueueScreen />, { wrapper });
    await vi.waitFor(() => expect(queueApi.listJobHistory).toHaveBeenCalledTimes(1));
    expect(screen.queryByRole('region', { name: 'Results to report' })).toBeNull();

    mockQueue({ jobs: [], refetch: vi.fn() });                              // the "complete" frame removes it
    view.rerender(<QueueScreen />);
    expect(await screen.findByTestId('finished-job-16')).toBeTruthy();
  });

  it('rereads finished jobs when a printer starts waiting for a plate clear', async () => {
    vi.mocked(queueApi.listJobHistory).mockResolvedValue([]);
    vi.mocked(fleetApi.useFleetData).mockReturnValue([[], vi.fn()] as never);
    const view = render(<QueueScreen />, { wrapper });
    await vi.waitFor(() => expect(queueApi.listJobHistory).toHaveBeenCalledTimes(1));

    vi.mocked(fleetApi.useFleetData).mockReturnValue([[{ id: '2', name: 'lava', nickname: 'lava', status: 'idle',
      confirmedIdle: true, awaitingPlateClear: true }], vi.fn()] as never);
    view.rerender(<QueueScreen />);
    await vi.waitFor(() => expect(queueApi.listJobHistory).toHaveBeenCalledTimes(2));
    vi.mocked(fleetApi.useFleetData).mockReturnValue([[], vi.fn()] as never);
  });

  it('does not ask about a job that failed before it reached a printer', async () => {
    vi.mocked(queueApi.listJobHistory).mockResolvedValue([
      finishedJob(21, { status: 'failed', assigned_printer_id: null }),
      finishedJob(22, { status: 'failed', assigned_printer_id: asPrinterId(2) }),
    ]);
    render(<QueueScreen />, { wrapper });
    await screen.findByTestId('finished-job-22');
    expect(screen.queryByTestId('finished-job-21')).toBeNull();
  });

  it('says so, on the All view, when finished jobs cannot be loaded', async () => {
    vi.mocked(queueApi.listJobHistory).mockRejectedValue(new Error('db down'));
    vi.spyOn(console, 'error').mockImplementation(() => {});
    render(<QueueScreen />, { wrapper });
    expect((await screen.findByRole('alert')).textContent).toContain('db down');
    vi.mocked(console.error).mockRestore();
  });

});
