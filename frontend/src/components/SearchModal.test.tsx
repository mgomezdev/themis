import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { SearchModal } from './SearchModal';
import type { ApiJob } from '../api/queue';
import type { Printer } from '../data/types';
import { asFileId, asJobId, asOrderId, asProjectId } from '../api/ids';

const navigateMock = vi.fn();

vi.mock('react-router-dom', async () => {
  const actual = await vi.importActual<typeof import('react-router-dom')>('react-router-dom');
  return { ...actual, useNavigate: () => navigateMock };
});

const JOBS: ApiJob[] = [
  {
    id: asJobId(101), uploaded_file_id: asFileId(1), plate_number: 1, order_id: asOrderId(5), project_id: null, assigned_printer_id: null,
    queue_position: 1, status: 'queued', overrides: null, block_reason: null,
    actual_filament_grams: null, actual_seconds: null, actual_filament_breakdown: null, deduction_skipped: null,
    estimate_status: null, estimate_seconds: null, estimate_filament_grams: null, estimate_filament_breakdown: null,
    estimate_preset_label: null, created_at: '2026-01-01T00:00:00Z', updated_at: '2026-01-01T00:00:00Z',
    materials: [], eligible_printers: [], model_targets: [], low_stock_warning: null, filament_cost: null, not_before: null, save_slice: false, save_slice_name: null, allow_cached_slice: false, sliced_version_id: null, slice_cache_info: null,
  },
];

const PRINTERS: Printer[] = [
  {
    id: 'p1', name: 'bambu_p1s', nickname: 'Sir Reginald', model: 'P1S', badge: 'P1S',
    buildVolume: '256x256x256', capabilities: [], chamber: false, status: 'idle',
    progress: 0, timeRemaining: 0, timeElapsed: 0, layer: null, nozzleTemp: 0, bedTemp: 0,
  } as unknown as Printer,
];

const pastJob = (over: Record<string, unknown>) => ({
  id: 55, uploaded_file_id: 30, plate_number: 2, order_id: null, project_id: 4, status: 'complete',
  completed_at: '2026-03-05T12:00:00Z', file_name: 'card_holder.3mf', project_name: 'Thank-you cards', ...over,
});
let history: unknown[] = [];

beforeEach(() => {
  history = [pastJob({})];
  navigateMock.mockClear();
  vi.stubGlobal('fetch', vi.fn((url: string) => {
    if (url.includes('/api/v1/orders')) {
      return Promise.resolve(new Response(JSON.stringify([
        { id: 5, order_type: 'standard', customer: 'Acme Robotics', title: 'Widget batch', due_date: null, notes: null, on_hold: false, parts: [], status: 'active', progress: 0, job_count: 1, created_at: '', updated_at: '' },
      ]), { status: 200 }));
    }
    if (url.includes('/api/v1/files')) {
      return Promise.resolve(new Response(JSON.stringify([
        ...(url.includes('include_removed=true') ? [{ id: 9, original_filename: 'thrown_away.stl', folder: '/', missing: true, kind: 'stl' }] : []),
        { id: 1, original_filename: 'bracket_v2.3mf', relative_path: 'bracket_v2.3mf', folder: '/', size_bytes: 100, plate_count: 1, uploaded_at: '', missing: false, tags: [], thumbnail_url: null, plate_thumbnails: [], kind: '3mf' },
        { id: 2, original_filename: 'clip PETG.gcode.3mf', relative_path: 'Prints/clip PETG.gcode.3mf', folder: '/Prints', size_bytes: 100, plate_count: 1, uploaded_at: '', missing: false, tags: [], thumbnail_url: null, plate_thumbnails: [], kind: 'gcode_3mf' },
      ]), { status: 200 }));
    }
    if (url.includes('/api/v1/projects')) {
      return Promise.resolve(new Response(JSON.stringify([
        { id: 4, name: 'Thank-you cards', customer: '', customer_id: 2, customer_name: 'Dana Smith', items: [] },
        { id: 6, name: 'Junk drawer', customer: '', customer_id: null, customer_name: null, items: [] },
      ]), { status: 200 }));
    }
    if (url.includes('/api/v1/jobs/history')) {
      return Promise.resolve(new Response(JSON.stringify(history), { status: 200 }));
    }
    return Promise.resolve(new Response('[]', { status: 200 }));
  }));
});

function renderModal(open = true) {
  const onClose = vi.fn();
  const utils = render(
    <MemoryRouter>
      <SearchModal open={open} onClose={onClose} jobs={JOBS} printers={PRINTERS} />
    </MemoryRouter>
  );
  return { onClose, ...utils };
}

describe('SearchModal', () => {
  it('renders nothing when closed', () => {
    renderModal(false);
    expect(screen.queryByPlaceholderText(/search projects/i)).toBeNull();
  });

  it('opens with an autofocused input', () => {
    renderModal(true);
    const input = screen.getByPlaceholderText(/search projects/i);
    expect(input).toBeTruthy();
    expect(document.activeElement).toBe(input);
  });

  it('shows no results for an empty query', () => {
    renderModal(true);
    expect(screen.queryByText('No results')).toBeNull();
    expect(screen.queryByText('Jobs')).toBeNull();
  });

  it('matches a printer by nickname', async () => {
    const user = userEvent.setup();
    renderModal(true);
    await user.type(screen.getByPlaceholderText(/search projects/i), 'Reginald');
    await waitFor(() => expect(screen.getByText('Printers')).toBeInTheDocument());
    expect(screen.getByText('Sir Reginald')).toBeTruthy();
  });

  it('matches a file by original_filename, lazily fetched on open', async () => {
    const user = userEvent.setup();
    renderModal(true);
    await user.type(screen.getByPlaceholderText(/search projects/i), 'bracket');
    // "bracket_v2.3mf" appears twice: once as the Job result (resolved via
    // uploaded_file_id) and once as the Files result itself.
    await waitFor(() => expect(screen.getAllByText('bracket_v2.3mf').length).toBe(2));
    expect(screen.getByText('Files')).toBeTruthy();
  });

  it('finds a job by a file that was deleted since, but does not offer the file', async () => {
    const user = userEvent.setup();
    render(<MemoryRouter><SearchModal open onClose={vi.fn()} jobs={[{ ...JOBS[0]!, id: asJobId(77), uploaded_file_id: asFileId(9) }]} printers={[]} /></MemoryRouter>);
    await user.type(screen.getByPlaceholderText(/search projects/i), 'thrown');
    expect(await screen.findByText('thrown_away.stl')).toBeInTheDocument();
    expect(screen.queryByText('Files')).toBeNull();
  });

  it('labels a sliced gcode file as such (BIZ-196)', async () => {
    const user = userEvent.setup();
    renderModal(true);
    await user.type(screen.getByPlaceholderText(/search projects/i), 'clip');
    await waitFor(() => expect(screen.getByText('clip PETG.gcode.3mf')).toBeInTheDocument());
    expect(screen.getByText('/Prints · sliced gcode')).toBeTruthy();
  });

  it('matches an order by customer name', async () => {
    const user = userEvent.setup();
    renderModal(true);
    await user.type(screen.getByPlaceholderText(/search projects/i), 'Acme');
    await waitFor(() => expect(screen.getByText('Widget batch')).toBeInTheDocument());
  });

  it('matches a job via its resolved file name', async () => {
    const user = userEvent.setup();
    renderModal(true);
    await user.type(screen.getByPlaceholderText(/search projects/i), 'bracket');
    await waitFor(() => expect(screen.getByText('Jobs')).toBeInTheDocument());
    // Job label resolves to the associated file's name, not a bare "Job #101"
    const jobEntries = screen.getAllByText('bracket_v2.3mf');
    expect(jobEntries.length).toBeGreaterThanOrEqual(1);
  });

  it('shows "No results" when nothing matches', async () => {
    const user = userEvent.setup();
    renderModal(true);
    await user.type(screen.getByPlaceholderText(/search projects/i), 'zzz_nonexistent');
    await waitFor(() => expect(screen.getByText('No results')).toBeInTheDocument());
  });

  it('navigates to /fleet and closes on selecting a printer result', async () => {
    const user = userEvent.setup();
    const { onClose } = renderModal(true);
    await user.type(screen.getByPlaceholderText(/search projects/i), 'Reginald');
    await waitFor(() => expect(screen.getByText('Sir Reginald')).toBeInTheDocument());
    await user.click(screen.getByText('Sir Reginald'));
    expect(navigateMock).toHaveBeenCalledWith('/fleet');
    expect(onClose).toHaveBeenCalled();
  });

  it('navigates to /jobs/{id} on selecting a job result', async () => {
    const user = userEvent.setup();
    renderModal(true);
    await user.type(screen.getByPlaceholderText(/search projects/i), 'bracket');
    await waitFor(() => expect(screen.getByText('Jobs')).toBeInTheDocument());
    const jobRow = screen.getAllByText('bracket_v2.3mf')[0];
    await user.click(jobRow!);
    expect(navigateMock).toHaveBeenCalledWith('/jobs/101');
  });

  it('pressing Enter selects the first result', async () => {
    const user = userEvent.setup();
    renderModal(true);
    const input = screen.getByPlaceholderText(/search projects/i);
    await user.type(input, 'Reginald');
    await waitFor(() => expect(screen.getByText('Sir Reginald')).toBeInTheDocument());
    await user.keyboard('{Enter}');
    expect(navigateMock).toHaveBeenCalledWith('/fleet');
  });

  it('closes on Escape', async () => {
    const user = userEvent.setup();
    const { onClose } = renderModal(true);
    await user.keyboard('{Escape}');
    expect(onClose).toHaveBeenCalled();
  });

  it('resets the query each time it is reopened', async () => {
    const user = userEvent.setup();
    const { rerender } = render(
      <MemoryRouter>
        <SearchModal open={true} onClose={vi.fn()} jobs={JOBS} printers={PRINTERS} />
      </MemoryRouter>
    );
    await user.type(screen.getByPlaceholderText(/search projects/i), 'Reginald');
    expect((screen.getByPlaceholderText<HTMLInputElement>(/search projects/i)).value).toBe('Reginald');

    rerender(
      <MemoryRouter>
        <SearchModal open={false} onClose={vi.fn()} jobs={JOBS} printers={PRINTERS} />
      </MemoryRouter>
    );
    rerender(
      <MemoryRouter>
        <SearchModal open={true} onClose={vi.fn()} jobs={JOBS} printers={PRINTERS} />
      </MemoryRouter>
    );
    expect((screen.getByPlaceholderText<HTMLInputElement>(/search projects/i)).value).toBe('');
  });

  async function search(text: string) {
    const user = userEvent.setup();
    const utils = renderModal(true);
    await user.type(screen.getByRole('textbox', { name: 'Search' }), text);
    return { user, ...utils };
  }

  it('finds a project by its customer and opens it', async () => {
    const { user } = await search('dana');
    await user.click(await screen.findByText('Dana Smith · Project #4'));
    expect(navigateMock).toHaveBeenCalledWith('/projects/4');
    expect(screen.queryByText('Junk drawer')).toBeNull();
  });

  it("finds a finished job by the customer's name plus a word of the file, in any order", async () => {
    const { user } = await search('holder dana');
    await user.click(await screen.findByText('card_holder.3mf · plate 2'));
    expect(navigateMock).toHaveBeenCalledWith('/jobs/55');
    expect(screen.queryByText('Projects')).toBeNull();   // "holder" is in no project
  });

  it('finds a job by the name given to it and labels it with that name', async () => {
    history = [pastJob({ name: 'Thank-you holder, gold' })];
    const { user } = await search('holder gold');
    await user.click(await screen.findByText('Thank-you holder, gold'));
    expect(navigateMock).toHaveBeenCalledWith('/jobs/55');
  });

  it('asks for more history than the server default', async () => {
    await search('card');
    await screen.findByText('card_holder.3mf · plate 2');
    expect(vi.mocked(fetch).mock.calls.map(c => c[0] as string)).toContainEqual(expect.stringContaining('limit=1000'));
  });

  it('lists a job held by both the queue and history once', async () => {
    history = [pastJob({ id: 101, status: 'failed', file_name: 'bracket_v2.3mf', plate_number: 1 })];
    await search('101');
    await screen.findByText('Jobs');
    expect(screen.getAllByRole('button', { name: /bracket_v2/ })).toHaveLength(1);
  });

  it('finds work finished since the last time it was open', async () => {
    const user = userEvent.setup();
    const modal = (open: boolean) => <MemoryRouter><SearchModal open={open} onClose={vi.fn()} jobs={[]} printers={[]} /></MemoryRouter>;
    const { rerender } = render(modal(true));
    await user.type(screen.getByRole('textbox', { name: 'Search' }), 'card_holder');
    await screen.findByText('card_holder.3mf · plate 2');

    history = [pastJob({ id: 56, plate_number: 1, file_name: 'lid.3mf' })];
    rerender(modal(false));
    rerender(modal(true));
    await user.type(screen.getByRole('textbox', { name: 'Search' }), 'lid');

    expect(await screen.findByText('lid.3mf')).toBeInTheDocument();
  });

  it('opens the chosen file, not just the Files screen', async () => {
    const { user } = await search('clip');
    await user.click(await screen.findByText('clip PETG.gcode.3mf'));
    expect(navigateMock).toHaveBeenCalledWith('/files?file=2');
  });

  it('finds a finished job by its project name', async () => {
    await search('thank-you holder');
    expect(await screen.findByText('card_holder.3mf · plate 2')).toBeInTheDocument();
  });

  it('keeps finished work in view behind a full queue of matches', async () => {
    const user = userEvent.setup();
    const live = Array.from({ length: 9 }, (_, i) => ({ ...JOBS[0]!, id: asJobId(200 + i), project_id: asProjectId(4) }));
    render(<MemoryRouter><SearchModal open onClose={vi.fn()} jobs={live} printers={[]} /></MemoryRouter>);
    await user.type(screen.getByRole('textbox', { name: 'Search' }), 'dana');
    expect(await screen.findByText('card_holder.3mf · plate 2')).toBeInTheDocument();
  });

  it('says so when a list fails to load, and still searches the rest', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    const stub = vi.mocked(fetch).getMockImplementation()!;
    vi.mocked(fetch).mockImplementation((url, init) => (url as string).includes('/jobs/history')
      ? Promise.resolve(new Response('{}', { status: 500 })) : stub(url, init));
    await search('dana');
    expect(await screen.findByRole('alert')).toHaveTextContent('results may be missing');
    expect(screen.getByText('Dana Smith · Project #4')).toBeInTheDocument();
  });
});
