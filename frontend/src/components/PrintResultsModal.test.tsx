import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { PrintResultsModal } from './PrintResultsModal';
import { closeoutProblem } from './closeout';
import { Reply, stubFetch } from '../test/fetchStub';
import type { PlateResults } from '../api/printers';
import { asJobId, asProjectId, asProjectItemId } from '../api/ids';

const PARTS = [{ project_item_id: asProjectItemId(50), file_name: 'Bracket.stl', quantity: 2 }, { project_item_id: asProjectItemId(51), file_name: 'Lid.stl', quantity: 1 }];
const LABELS = ['bracket_id_0_copy_0', 'bracket_id_0_copy_1', 'lid_id_1_copy_0'];
const square = (x: number): [number, number][] => [[x, 10], [x + 20, 10], [x + 20, 30], [x, 30]];
const objects = (skipped: string[] = []) => LABELS.map((label, i) => ({
  label, footprint: { polygon: square(10 + 40 * i) }, skipped: skipped.includes(label),
  state: skipped.includes(label) ? 'failed' as const : 'ok' as const,
}));
const pending = (over: Partial<PlateResults> = {}): PlateResults => ({
  job_id: asJobId(5), project_id: asProjectId(7), test_print_waiver_id: null, print_failed: false, parts: PARTS, project_job: true,
  bed: { width: 200, depth: 200, origin: { x: 0, y: 0 } }, objects: objects(), ...over,
});
const NOTICE = /This print ended in a failure/;
const row = (label: string) => screen.getAllByRole('button').find(b => b.getAttribute('data-label') === label)!;
const panel = (label: string) => within(screen.getByRole('group', { name: `Result for ${label}` }));
const posted = (api: ReturnType<typeof stubFetch>, i = 0) => api.to('POST', '/api/v1/printers/1/plate-cleared')[i]?.body;

afterEach(() => vi.unstubAllGlobals());

describe('PrintResultsModal: plate map closeout (BIZ-404)', () => {
  it('with no clicks the plate closes as fully succeeded', async () => {
    const api = stubFetch({ 'POST /api/v1/printers/1/plate-cleared': { ok: true } });
    render(<PrintResultsModal printerId="1" pending={pending()} onClose={() => {}} onDone={() => {}} />);
    expect(screen.getByRole('list', { name: 'Objects' })).toBeTruthy();
    expect(screen.queryByRole('spinbutton')).toBeNull();                 // the per-part count inputs are gone
    fireEvent.click(screen.getByRole('button', { name: 'Clear plate' }));
    await waitFor(() => expect(posted(api)).toEqual({ report_later: true, job_id: 5, objects: [], whole_plate_failed: false }));
  });

  it('marks red and yellow objects with their parts; green objects never ask for one', async () => {
    const api = stubFetch({ 'POST /api/v1/printers/1/plate-cleared': { ok: true } });
    render(<PrintResultsModal printerId="1" pending={pending()} onClose={() => {}} onDone={() => {}} />);
    fireEvent.click(row(LABELS[0]!));
    expect(panel(LABELS[0]!).queryByRole('combobox')).toBeNull();          // green: no part picker
    fireEvent.click(panel(LABELS[0]!).getByRole('button', { name: 'Failed' }));
    expect(screen.getByRole('status')).toHaveTextContent(`Pick which part ${LABELS[0]} was`);
    expect(screen.getByRole('button', { name: 'Clear plate' })).toBeDisabled();
    fireEvent.change(panel(LABELS[0]!).getByRole('combobox', { name: `Part for ${LABELS[0]}` }), { target: { value: '50' } });
    fireEvent.click(row(LABELS[2]!));
    fireEvent.click(panel(LABELS[2]!).getByRole('button', { name: 'Did not print' }));
    fireEvent.change(panel(LABELS[2]!).getByRole('combobox'), { target: { value: '51' } });
    expect(screen.queryByRole('status')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Clear plate' }));
    await waitFor(() => expect(posted(api)).toEqual({ report_later: true, job_id: 5, whole_plate_failed: false, objects: [
      { label: LABELS[0], state: 'failed', project_item_id: asProjectItemId(50) },
      { label: LABELS[2], state: 'not_printed', project_item_id: asProjectItemId(51) }] }));
  });

  it('setting an object back to Succeeded unmarks it', async () => {
    const api = stubFetch({ 'POST /api/v1/printers/1/plate-cleared': { ok: true } });
    render(<PrintResultsModal printerId="1" pending={pending()} onClose={() => {}} onDone={() => {}} />);
    fireEvent.click(row(LABELS[1]!));
    fireEvent.click(panel(LABELS[1]!).getByRole('button', { name: 'Failed' }));
    fireEvent.click(panel(LABELS[1]!).getByRole('button', { name: 'Succeeded' }));
    fireEvent.click(screen.getByRole('button', { name: 'Clear plate' }));
    await waitFor(() => expect(posted(api)).toEqual({ report_later: true, job_id: 5, objects: [], whole_plate_failed: false }));
  });

  it('refuses more of a part than the plate held', () => {
    render(<PrintResultsModal printerId="1" pending={pending()} onClose={() => {}} onDone={() => {}} />);
    for (const label of LABELS.slice(0, 2)) {
      fireEvent.click(row(label));
      fireEvent.click(panel(label).getByRole('button', { name: 'Failed' }));
      fireEvent.change(panel(label).getByRole('combobox'), { target: { value: '51' } });   // Lid × 1, twice
    }
    expect(screen.getByRole('status')).toHaveTextContent('More of Lid.stl marked than the plate held (1)');
    expect(screen.getByRole('button', { name: 'Clear plate' })).toBeDisabled();
  });

  it('skipped objects arrive red and can be changed to yellow', async () => {
    const api = stubFetch({ 'POST /api/v1/printers/1/plate-cleared': { ok: true } });
    render(<PrintResultsModal printerId="1" pending={pending({ objects: objects([LABELS[1]!]) })} onClose={() => {}} onDone={() => {}} />);
    expect(screen.getByRole('status')).toHaveTextContent(`Pick which part ${LABELS[1]} was`);
    fireEvent.click(row(LABELS[1]!));
    expect(panel(LABELS[1]!).getByText('(skipped during the print)')).toBeTruthy();
    expect(panel(LABELS[1]!).getByRole('button', { name: 'Failed' })).toHaveAttribute('aria-pressed', 'true');
    fireEvent.click(panel(LABELS[1]!).getByRole('button', { name: 'Did not print' }));
    fireEvent.change(panel(LABELS[1]!).getByRole('combobox'), { target: { value: '50' } });
    fireEvent.click(screen.getByRole('button', { name: 'Clear plate' }));
    await waitFor(() => expect(posted(api)).toEqual({ report_later: true, job_id: 5, whole_plate_failed: false,
      objects: [{ label: LABELS[1], state: 'not_printed', project_item_id: asProjectItemId(50) }] }));
  });

  it('"Whole plate failed" marks everything red with no picks; an edit after it keeps the others red', async () => {
    const api = stubFetch({ 'POST /api/v1/printers/1/plate-cleared': { ok: true } });
    const { unmount } = render(<PrintResultsModal printerId="1" pending={pending()} onClose={() => {}} onDone={() => {}} />);
    fireEvent.click(screen.getByRole('button', { name: 'Whole plate failed' }));
    expect(screen.queryByRole('status')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Clear plate' }));
    await waitFor(() => expect(posted(api)).toEqual({ report_later: true, job_id: 5, objects: [], whole_plate_failed: true }));
    unmount();

    render(<PrintResultsModal printerId="1" pending={pending()} onClose={() => {}} onDone={() => {}} />);
    fireEvent.click(screen.getByRole('button', { name: 'Whole plate failed' }));
    fireEvent.click(row(LABELS[2]!));
    fireEvent.click(panel(LABELS[2]!).getByRole('button', { name: 'Did not print' }));
    expect(screen.getByRole('button', { name: 'Whole plate failed' })).toHaveAttribute('aria-pressed', 'false');
    fireEvent.change(panel(LABELS[2]!).getByRole('combobox'), { target: { value: '51' } });
    // The other two are still failed: they need their parts before the plate can be closed out.
    expect(screen.getByRole('button', { name: 'Clear plate' })).toBeDisabled();
    for (const label of [LABELS[0]!, LABELS[1]!]) {
      fireEvent.click(row(label));
      expect(panel(label).getByRole('button', { name: 'Failed' })).toHaveAttribute('aria-pressed', 'true');
      fireEvent.change(panel(label).getByRole('combobox'), { target: { value: '50' } });
    }
    fireEvent.click(screen.getByRole('button', { name: 'Clear plate' }));
    await waitFor(() => expect(posted(api, 1)).toEqual({ report_later: true, job_id: 5, whole_plate_failed: false, objects: [
      { label: LABELS[0], state: 'failed', project_item_id: asProjectItemId(50) },
      { label: LABELS[1], state: 'failed', project_item_id: asProjectItemId(50) },
      { label: LABELS[2], state: 'not_printed', project_item_id: asProjectItemId(51) },
    ] }));
  });

  it('on a failed print, marking the usable object succeeded credits only that one (a one-part plate needs no picks)', async () => {
    const api = stubFetch({ 'POST /api/v1/printers/1/plate-cleared': { ok: true } });
    const one = [{ project_item_id: asProjectItemId(50), file_name: 'Bracket.stl', quantity: 3 }];
    render(<PrintResultsModal printerId="1" pending={pending({ print_failed: true, parts: one })}
                              onClose={() => {}} onDone={() => {}} />);
    fireEvent.click(row(LABELS[1]!));
    fireEvent.click(panel(LABELS[1]!).getByRole('button', { name: 'Succeeded' }));
    fireEvent.click(screen.getByRole('button', { name: 'Clear plate' }));
    await waitFor(() => expect(posted(api)).toEqual({ report_later: true, job_id: 5, whole_plate_failed: false, objects: [
      { label: LABELS[0], state: 'failed', project_item_id: asProjectItemId(50) },
      { label: LABELS[2], state: 'failed', project_item_id: asProjectItemId(50) },
    ] }));
  });

  it('a failed print opens on "whole plate failed" with the notice', async () => {
    const api = stubFetch({ 'POST /api/v1/printers/1/plate-cleared': { ok: true } });
    render(<PrintResultsModal printerId="1" pending={pending({ print_failed: true })} onClose={() => {}} onDone={() => {}} />);
    expect(screen.getByText(NOTICE)).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Whole plate failed' })).toHaveAttribute('aria-pressed', 'true');
    fireEvent.click(screen.getByRole('button', { name: 'Clear plate' }));
    await waitFor(() => expect(posted(api)).toEqual({ report_later: true, job_id: 5, objects: [], whole_plate_failed: true }));
  });

  it('a completed print opens with nothing failed and no notice', () => {
    render(<PrintResultsModal printerId="1" pending={pending()} onClose={() => {}} onDone={() => {}} />);
    expect(screen.queryByText(NOTICE)).toBeNull();
    expect(screen.getByRole('button', { name: 'Whole plate succeeded' })).toHaveAttribute('aria-pressed', 'true');
  });

  it('a job outside project processing marks objects with no part to pick', async () => {
    const api = stubFetch({ 'POST /api/v1/printers/1/plate-cleared': { ok: true } });
    render(<PrintResultsModal printerId="1" pending={pending({ parts: [], project_job: false, project_id: null })}
                              onClose={() => {}} onDone={() => {}} />);
    fireEvent.click(row(LABELS[0]!));
    fireEvent.click(panel(LABELS[0]!).getByRole('button', { name: 'Failed' }));
    expect(panel(LABELS[0]!).queryByRole('combobox')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Clear plate' }));
    await waitFor(() => expect(posted(api)).toEqual({ report_later: true, job_id: 5, whole_plate_failed: false,
      objects: [{ label: LABELS[0], state: 'failed' }] }));
  });

  it('with no objects at all only the whole-plate buttons remain', async () => {
    const api = stubFetch({ 'POST /api/v1/printers/1/plate-cleared': { ok: true } });
    render(<PrintResultsModal printerId="1" pending={pending({ objects: [], bed: null })} onClose={() => {}} onDone={() => {}} />);
    expect(screen.queryByRole('list', { name: 'Objects' })).toBeNull();
    expect(screen.getByText(/Did this plate print\?/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Whole plate failed' }));
    fireEvent.click(screen.getByRole('button', { name: 'Whole plate succeeded' }));
    fireEvent.click(screen.getByRole('button', { name: 'Clear plate' }));
    await waitFor(() => expect(posted(api)).toEqual({ report_later: true, job_id: 5, objects: [], whole_plate_failed: false }));
  });
});

describe('closeoutProblem', () => {
  it('needs nothing on a job with no parts', () => {
    expect(closeoutProblem(pending({ project_job: false }), { a: { state: 'failed', part: null } })).toBeNull();
  });
});

describe('PrintResultsModal: late report mode', () => {
  it('saves through onSubmit (not the printer) with a "Save results" button', async () => {
    const api = stubFetch({});
    const onSubmit = vi.fn().mockResolvedValue(undefined);
    const onDone = vi.fn();
    render(<PrintResultsModal pending={pending()} onClose={() => {}} onDone={onDone} onSubmit={onSubmit} />);
    expect(screen.queryByRole('button', { name: 'Clear plate' })).toBeNull();
    fireEvent.click(row(LABELS[0]!));
    fireEvent.click(panel(LABELS[0]!).getByRole('button', { name: 'Did not print' }));
    fireEvent.change(panel(LABELS[0]!).getByRole('combobox'), { target: { value: '50' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save results' }));
    await waitFor(() => expect(onDone).toHaveBeenCalled());
    expect(onSubmit).toHaveBeenCalledWith({ whole_plate_failed: false,
      objects: [{ label: LABELS[0], state: 'not_printed', project_item_id: asProjectItemId(50) }] });
    expect(api.calls).toEqual([]);
  });

  it('shows the server message and stays open when the report is refused', async () => {
    const onDone = vi.fn();
    const onSubmit = vi.fn().mockRejectedValue(new Error('Plate already reported'));
    render(<PrintResultsModal pending={pending()} onClose={() => {}} onDone={onDone} onSubmit={onSubmit} />);
    fireEvent.click(screen.getByRole('button', { name: 'Save results' }));
    await screen.findByText('Plate already reported');
    expect(onDone).not.toHaveBeenCalled();
  });
});

describe('job closeout API (History wiring)', () => {
  it('posts the closeout to /jobs/{id}/results and surfaces a 409 detail', async () => {
    const { reportJobResults } = await import('../api/queue');
    const api = stubFetch({ 'POST /api/v1/jobs/9/results': new Reply(409, { detail: 'Its parts are already being reprinted' }) });
    const closeout = { objects: [{ label: 'a', state: 'failed' as const, project_item_id: asProjectItemId(1) }], whole_plate_failed: false };
    await expect(reportJobResults(asJobId(9), closeout)).rejects.toThrow('Its parts are already being reprinted');
    expect(api.to('POST', '/api/v1/jobs/9/results')[0]!.body).toEqual(closeout);
  });

  it('loads a job\'s plate results and builds the snapshot URL', async () => {
    const { getJobPlateResults, closeoutSnapshotUrl } = await import('../api/queue');
    stubFetch({ 'GET /api/v1/jobs/9/plate-results': pending({ job_id: asJobId(9) }) });
    expect((await getJobPlateResults(asJobId(9))).objects).toHaveLength(3);
    expect(closeoutSnapshotUrl(asJobId(9))).toMatch(/^\/api\/v1\/jobs\/9\/closeout\/snapshot/);
  });
});
