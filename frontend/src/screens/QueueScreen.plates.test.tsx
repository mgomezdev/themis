import { describe, it, expect, vi, beforeEach } from 'vitest';
import { thumbSrcs } from '../test/printerThumbs';
import { render, screen, within, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { QueueScreen } from './QueueScreen';
import type { ApiJob } from '../api/queue';
import type { Printer } from '../data/types';

// Queue ↔ printer truth (clear-plate), the sort control and the load-error state.

vi.mock('../api/queue', () => ({
  useQueue: vi.fn(),
  useFilePlates: vi.fn(() => ({ getPlate: () => null, getFileName: () => null })),
  cancelJob: vi.fn(), unblockJob: vi.fn(), reorderJob: vi.fn(),
  getSliceFailures: vi.fn(() => Promise.resolve([])),
  getJobDetails: vi.fn(() => Promise.resolve({ printer_configs: [] })),
  verifySlice: vi.fn(), setJobProject: vi.fn(),
  plateThumbnailUrl: vi.fn(() => null),
  getQueuePools: vi.fn(() => Promise.resolve([])),
  listJobHistory: vi.fn(() => Promise.resolve([])),
  getJobPlateResults: vi.fn(),
  reportJobResults: vi.fn(),
}));
vi.mock('../api/projects', () => ({ useProjects: vi.fn(() => ({ projects: [], refetch: vi.fn() })) }));
vi.mock('../api/fleet', () => ({ useFleetData: vi.fn() }));
vi.mock('../api/printers', () => ({
  getPlateResults: vi.fn(() => Promise.resolve(null)),
  markPlateCleared: vi.fn(() => Promise.resolve({})),
  resumeHold: vi.fn(),
}));

import * as queueApi from '../api/queue';
import * as fleetApi from '../api/fleet';
import * as printersApi from '../api/printers';
import { apiJobOut } from '../test/apiFixtures';
import { asFileId, asJobId, asPrinterId } from '../api/ids';

const LONG_AGO = '2026-01-01T00:00:00Z';

function job(over: Partial<ApiJob>): ApiJob {
  return apiJobOut({
    id: asJobId(1), uploaded_file_id: asFileId(10), plate_number: 1, assigned_printer_id: null,
    queue_position: 1, status: 'queued', block_reason: null, materials: [], eligible_printers: [],
    created_at: LONG_AGO, updated_at: LONG_AGO, estimate_status: 'done', estimate_seconds: 600,
    ...over,
  });
}

function printer(over: Partial<Printer>): Printer {
  return { id: '2', name: 'Barnabus', nickname: 'Barnabus', status: 'idle', progress: 0, timeRemaining: 0,
           awaitingPlateClear: true, confirmedIdle: true, layer: null, ...over } as Printer;
}

const refetch = vi.fn();
const refetchFleet = vi.fn();

function setup(jobs: ApiJob[], printers: Printer[], load: { status: 'loading' | 'ready' | 'error'; error: string | null } = { status: 'ready', error: null }) {
  vi.mocked(queueApi.useQueue).mockReturnValue({ jobs, refetch, ...load });
  vi.mocked(fleetApi.useFleetData).mockReturnValue([printers, refetchFleet, { status: 'ready', error: null }]);
  return render(<MemoryRouter><QueueScreen /></MemoryRouter>);
}

beforeEach(() => { vi.clearAllMocks(); });

describe('QueueScreen paused print', () => {
  const printing = () => job({ status: 'printing', assigned_printer_id: asPrinterId(2), updated_at: new Date().toISOString() });

  it('shows the job as paused with the printer\'s reason, on the card and in the panel', async () => {
    setup([printing()], [printer({ status: 'paused', confirmedIdle: false, statusReason: 'T0: Detect filament tangled!' })]);
    expect(screen.getByText('Paused', { selector: '.pill, .pill *' })).toBeInTheDocument();
    expect(screen.queryByText('Printing')).toBeNull();
    expect(screen.getByText('T0: Detect filament tangled!')).toBeInTheDocument();
    expect(thumbSrcs()).toEqual(['/api/v1/printers/2/image']);
    expect(screen.queryByRole('button', { name: /Ready for new work/ })).toBeNull();

    await userEvent.click(screen.getByText('T0: Detect filament tangled!'));
    expect(screen.getAllByText(/T0: Detect filament tangled!/)).toHaveLength(2);
  });

  it('says so when the printer gives no reason, and nothing while it prints', () => {
    const { unmount } = setup([printing()], [printer({ status: 'paused', confirmedIdle: false, statusReason: null })]);
    expect(screen.getByText("No reason available. Check the printer's screen.")).toBeInTheDocument();
    unmount();
    setup([printing()], [printer({ status: 'printing', confirmedIdle: false })]);
    expect(screen.queryByText(/No reason available/)).toBeNull();
  });
});

describe('QueueScreen clear-plate', () => {
  it('shows a finished print still marked printing as "Clear plate" with the ready button, not a progress bar', async () => {
    const { container } = setup([job({ status: 'printing', assigned_printer_id: asPrinterId(2) })], [printer({})]);
    expect(screen.getByText('Clear plate')).toBeInTheDocument();
    expect(screen.queryByText('Printing')).toBeNull();
    expect(container.querySelector('.progress')).toBeNull();
    expect(screen.getByText(/print ended/)).toBeInTheDocument();
    expect(thumbSrcs()).toEqual(['/api/v1/printers/2/image']);

    await userEvent.click(screen.getByRole('button', { name: /Ready for new work/ }));
    await waitFor(() => expect(printersApi.markPlateCleared).toHaveBeenCalledWith('2', { report_later: true }));
    expect(refetch).toHaveBeenCalled();
    expect(refetchFleet).toHaveBeenCalled();
    // the card covers this printer, so the strip doesn't repeat it
    expect(screen.queryByTestId('plates-to-clear')).toBeNull();
  });

  it('keeps a live print as Printing with its progress bar', () => {
    const { container } = setup([job({ status: 'printing', assigned_printer_id: asPrinterId(2) })],
                                [printer({ status: 'printing', progress: 40, confirmedIdle: false })]);
    expect(screen.getByText('Printing')).toBeInTheDocument();
    expect(screen.queryByText('Clear plate')).toBeNull();
    expect(thumbSrcs()).toEqual(['/api/v1/printers/2/image?animated=true']);
    expect(container.querySelector('.progress')).not.toBeNull();
  });

  it('lists a printer waiting for a plate clear whose job already left the queue', async () => {
    setup([], [printer({ id: '7', nickname: 'Minerva' }), printer({ id: '8', nickname: 'Busy', status: 'printing', confirmedIdle: false })]);
    const strip = screen.getByTestId('plates-to-clear');
    expect(within(strip).getByText('1 plate to clear')).toBeInTheDocument();
    expect(within(strip).getByText('Minerva')).toBeInTheDocument();
    expect(within(strip).queryByText('Busy')).toBeNull();
    await userEvent.click(within(strip).getByRole('button', { name: /Ready for new work/ }));
    await waitFor(() => expect(printersApi.markPlateCleared).toHaveBeenCalledWith('7', { report_later: true }));
  });
});

describe('QueueScreen sort', () => {
  it('shows a job by its given name in place of the plate number', () => {
    setup([job({ name: 'Card holder', plate_number: 3 })], []);
    expect(screen.getByText('Card holder')).toBeInTheDocument();
    expect(screen.queryByText('Plate 3')).toBeNull();
  });

  it('reorders the waiting jobs by the chosen key', async () => {
    setup([
      job({ id: asJobId(1), plate_number: 1, queue_position: 1, estimate_seconds: 3600 }),
      job({ id: asJobId(2), plate_number: 2, queue_position: 2, estimate_seconds: 600 }),
    ], []);
    const titles = () => screen.getAllByText(/^Plate \d$/).map(e => e.textContent);
    expect(titles()).toEqual(['Plate 1', 'Plate 2']);
    await userEvent.selectOptions(screen.getByRole('combobox', { name: 'Sort' }), 'shortest');
    expect(titles()).toEqual(['Plate 2', 'Plate 1']);
  });

  it('has no duplicate in-page New job button (the topbar has it)', () => {
    setup([], []);
    expect(screen.queryByRole('button', { name: /New job/ })).toBeNull();
  });
});

describe('QueueScreen load states', () => {
  it('says the queue could not load (with Retry) instead of "Nothing here"', async () => {
    setup([], [], { status: 'error', error: 'HTTP 502' });
    expect(screen.getByRole('alert')).toHaveTextContent("Couldn't load the queue. HTTP 502");
    expect(screen.queryByText('Nothing here')).toBeNull();
    await userEvent.click(screen.getByRole('button', { name: /Retry/ }));
    expect(refetch).toHaveBeenCalled();
  });

  it('shows loading, not empty, before the first answer', () => {
    setup([], [], { status: 'loading', error: null });
    expect(screen.getByRole('status')).toHaveTextContent('Loading the queue');
    expect(screen.queryByText('Nothing here')).toBeNull();
  });

  it('shows the empty state once the server answered with no jobs', () => {
    setup([], [], { status: 'ready', error: null });
    expect(screen.getByText('Nothing here')).toBeInTheDocument();
  });
});
