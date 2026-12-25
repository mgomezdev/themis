import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { Reply, stubFetch, type Call } from '../test/fetchStub';
import { FilesScreen } from './FilesScreen';

const file = (id: number, name: string, over: object = {}) => ({
  id, original_filename: name, relative_path: name, folder: '/A', size_bytes: 2048, plate_count: 1, uploaded_at: '2026-06-01T10:00:00Z',
  missing: false, kind: name.endsWith('.stl') ? 'stl' : '3mf', tags: [], part_names: [], thumbnail_url: null, plate_thumbnails: [],
  sliced_version_count: 0, sliced_version: null, eligibility: null, ...over,
});
const uses = (over: object = {}) => ({ jobs: 0, projects: 0, parts: 0, sliced_versions: 0, linked_files: 0, ...over });
const FOOT = file(1, 'foot.stl', { missing: true, tags: [{ id: 5, name: 'PLA', category: '', color: '' }] });
const ARM = file(2, 'arm.stl', { missing: true });
const NEW = file(3, 'foot new.stl', { folder: '/B' });
const OTHER = file(4, 'other.stl', { folder: '/' });
const KIT = file(6, 'kit.3mf');
const LOST = [
  { file: FOOT, used_by: uses({ jobs: 2, parts: 1 }), suggestions: [{ file_id: 3, filename: 'foot new.stl', folder: '/B', size_bytes: 2048, reason: 'same_content' }] },
  { file: ARM, used_by: uses(), suggestions: [] },
];
const FILES = [FOOT, ARM, NEW, OTHER, KIT];

/** The server's view, so a repair or a removal shows in what is loaded next. */
function setup(over: Record<string, unknown> = {}, lost: { file: ReturnType<typeof file> }[] = LOST) {
  const state = { lost };
  const gone = (id: number) => { state.lost = state.lost.filter(l => l.file.id !== id); };
  const list = () => FILES.filter(f => !f.missing || state.lost.some(l => l.file.id === f.id));
  const api = stubFetch({
    'GET /api/v1/files?sort=updated': list, 'GET /api/v1/files': list,
    'GET /api/v1/files/dirs': { name: 'All files', path: '', count: 5, others: 0, children: {} }, 'GET /api/v1/tags': [],
    'GET /api/v1/files/lost': () => state.lost, 'GET /api/v1/files/duplicates': [],
    'GET /api/v1/files/1/parts': [], 'GET /api/v1/files/part-names': [], 'GET /api/v1/library/files/1/origin': { origin: null },
    'GET /api/v1/files/1/links': { prints: [], printed_by: [], completed_jobs: 0 },
    'POST /api/v1/files/1/repair': () => { gone(1); return { ...NEW, id: 1 }; },
    'DELETE /api/v1/files/1': () => { gone(1); return { deleted: 1, deleted_versions: [] }; },
    'DELETE /api/v1/files/2': () => { gone(2); return { deleted: 2, deleted_versions: [] }; },
    ...over,
  });
  return { ...api, changes: () => api.calls.filter((c: Call) => c.method !== 'GET').map(c => [c.method, c.url, c.body]) };
}
const show = () => render(<MemoryRouter><FilesScreen /></MemoryRouter>);
const openReview = async () => {
  show();
  fireEvent.click(await screen.findByRole('button', { name: 'Review lost files' }));
  return screen.findByRole('region', { name: 'Lost files' });
};
const openRepair = async () => {
  fireEvent.click(within(await openReview()).getByRole('button', { name: 'Repair /A/foot.stl' }));
  return screen.findByRole('dialog', { name: 'Repair foot.stl' });
};

beforeEach(() => { localStorage.clear(); });

describe('FilesScreen — lost files', () => {
  it('says in the library that files are lost, and flags them there', async () => {
    setup();
    show();
    expect(await screen.findByText('2 files are not on the disk any more. Tags, links and history are kept.')).toBeInTheDocument();
    expect(screen.getAllByText('Lost: not on the disk')).toHaveLength(2);
    fireEvent.click(screen.getByRole('button', { name: 'List view' }));
    expect(screen.getAllByText('Lost: not on the disk')).toHaveLength(2);
  });

  it('does not call a file lost that is back by the time the lost ones are looked up', async () => {
    setup({ 'GET /api/v1/files?sort=updated': FILES, 'GET /api/v1/files': FILES }, LOST.slice(1));
    show();
    expect(await screen.findByText('1 file is not on the disk any more. Tags, links and history are kept.')).toBeInTheDocument();
    await waitFor(() => expect(screen.getAllByText('Lost: not on the disk')).toHaveLength(1));
    expect(screen.getByText('foot.stl')).toBeInTheDocument();
  });

  it('says nothing when nothing is lost', async () => {
    setup({}, []);
    show();
    await screen.findByLabelText('Select other.stl');
    expect(screen.queryByRole('button', { name: 'Review lost files' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Lost & duplicates' }));
    expect(await screen.findByText('Nothing is lost')).toBeInTheDocument();
    expect(await screen.findByText('No duplicates')).toBeInTheDocument();
  });

  it('lists each with what hangs on it and what it could be now', async () => {
    setup();
    const review = await openReview();
    expect(screen.getByRole('button', { name: 'Lost & duplicates (2)' })).toBeInTheDocument();
    expect(within(review).getByText('2 jobs · 1 part · 1 tag')).toBeInTheDocument();
    expect(within(review).getByText('Same content as /B/foot new.stl')).toBeInTheDocument();
    expect(within(review).getByText('Nothing uses it')).toBeInTheDocument();
  });

  it('repairs with the suggested file, only once it is confirmed', async () => {
    const api = setup();
    const dialog = await openRepair();
    expect(within(dialog).getByRole('button', { name: 'Repair' })).toBeDisabled();
    fireEvent.click(within(within(dialog).getByRole('list', { name: 'Suggested files' })).getByRole('button', { name: /foot new\.stl/ }));
    expect(within(dialog).getByRole('status').textContent).toContain('foot.stl becomes /B/foot new.stl');
    expect(api.changes()).toEqual([]);

    fireEvent.click(within(dialog).getByRole('button', { name: 'Repair' }));

    expect(await screen.findByText('Repaired: foot.stl is now /B/foot new.stl.')).toBeInTheDocument();
    expect(api.changes()).toEqual([['POST', '/api/v1/files/1/repair', { file_id: 3 }]]);
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(await screen.findByRole('button', { name: 'Lost & duplicates (1)' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Repair /A/foot.stl' })).toBeNull();
  });

  it('offers the other files of its kind that are there, by name or folder', async () => {
    setup();
    const dialog = await openRepair();
    const names = () => within(within(dialog).getByRole('list', { name: 'Library files' })).queryAllByRole('button').map(b => b.textContent);
    await waitFor(() => expect(names()).toEqual(['other.stl/ · 2.0 KB']));     // not the suggested one again, a lost one, or a 3MF
    fireEvent.change(within(dialog).getByLabelText('Search files'), { target: { value: 'nothing like it' } });
    expect(names()).toEqual([]);
    expect(within(dialog).getByText('No matching files')).toBeInTheDocument();
  });

  it('shows why a repair was refused and stays open', async () => {
    setup({ 'POST /api/v1/files/1/repair': new Reply(409, { detail: 'Job #7 is using foot new.stl right now. Try again when it is done' }) });
    const dialog = await openRepair();
    fireEvent.click(within(dialog).getByRole('button', { name: /foot new\.stl/ }));
    fireEvent.click(within(dialog).getByRole('button', { name: 'Repair' }));
    expect((await within(dialog).findByRole('alert')).textContent).toBe('Job #7 is using foot new.stl right now. Try again when it is done');
    expect(within(dialog).getByRole('button', { name: 'Repair' })).toBeEnabled();
  });

  const upload = async (dialog: HTMLElement) => {
    fireEvent.change(within(dialog).getByLabelText('Upload the file'), { target: { files: [new File(['x'], 'foot v2.stl')] } });
    await act(async () => {});
  };

  it('repairs with a file uploaded to the folder the lost one was in', async () => {
    const api = setup({ 'POST /api/v1/files/upload': file(9, 'foot v2.stl') });
    await upload(await openRepair());
    await waitFor(() => expect(api.changes()).toHaveLength(2));
    const [[, , form], repair] = api.changes() as [[string, string, FormData], unknown];
    expect([form.get('folder'), (form.get('file') as File).name]).toEqual(['/A', 'foot v2.stl']);
    expect(repair).toEqual(['POST', '/api/v1/files/1/repair', { file_id: 9 }]);
  });

  it('is done when the upload itself went to the lost entry', async () => {
    const api = setup({ 'POST /api/v1/files/upload': file(1, 'foot.stl') });
    await upload(await openRepair());
    expect(await screen.findByText('Repaired: foot.stl is now /A/foot.stl.')).toBeInTheDocument();
    expect(api.changes().map(c => c[1])).toEqual(['/api/v1/files/upload']);
  });

  it('says where the uploaded file is when the repair fails after it', async () => {
    setup({ 'POST /api/v1/files/upload': file(9, 'foot v2.stl'), 'POST /api/v1/files/1/repair': new Reply(409, { detail: 'no' }) });
    const dialog = await openRepair();
    await upload(dialog);
    expect((await within(dialog).findByRole('alert')).textContent).toBe('foot v2.stl is in the library now, but the repair failed: no');
  });

  it('removes one after asking', async () => {
    const api = setup();
    const review = await openReview();
    fireEvent.click(within(review).getByRole('button', { name: 'Remove /A/foot.stl' }));
    expect(api.changes()).toEqual([]);
    fireEvent.click(within(screen.getByRole('group', { name: 'Remove “foot.stl” with its tags and part links? Its job history stays.' }))
      .getByRole('button', { name: 'Remove' }));
    expect(await screen.findByRole('button', { name: 'Lost & duplicates (1)' })).toBeInTheDocument();
    expect(api.changes()).toEqual([['DELETE', '/api/v1/files/1', undefined]]);
  });

  it('removes the selected ones and says which stayed, and why', async () => {
    const api = setup({ 'DELETE /api/v1/files/1': new Reply(409, { detail: 'File is used by project “Vela”' }) });
    const review = await openReview();
    expect(within(review).getByRole('button', { name: 'Remove selected' })).toBeDisabled();
    fireEvent.click(within(review).getByLabelText('Select all'));
    fireEvent.click(within(review).getByRole('button', { name: 'Remove selected (2)' }));
    fireEvent.click(within(review).getByRole('button', { name: 'Remove' }));
    expect((await screen.findByRole('alert')).textContent).toBe('Not removed:/A/foot.stl: File is used by project “Vela”');
    expect(api.changes().map(c => c[1])).toEqual(['/api/v1/files/1', '/api/v1/files/2']);
    expect(await within(review).findByRole('button', { name: 'Remove selected (1)' })).toBeInTheDocument();
  });

  it('asks what to do with the sliced versions of a removed model', async () => {
    const api = setup({
      'DELETE /api/v1/files/1': new Reply(409, { detail: { message: 'm', versions: [{ id: 7, file_id: 8, name: 'foot.gcode', folder: '/S' }] } }),
      'DELETE /api/v1/files/1?versions=keep': { deleted: 1, deleted_versions: [] },
    });
    const review = await openReview();
    fireEvent.click(within(review).getByRole('button', { name: 'Remove /A/foot.stl' }));
    fireEvent.click(within(review).getByRole('button', { name: 'Remove' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Delete model, keep versions as gcode' }));
    await waitFor(() => expect(api.changes().map(c => c[1])).toEqual(['/api/v1/files/1', '/api/v1/files/1?versions=keep']));
  });

  it('can be repaired, not printed, from its details', async () => {
    setup();
    show();
    fireEvent.click(await screen.findByText('foot.stl'));
    const box = await screen.findByRole('group', { name: 'Lost file' });
    expect(screen.getByRole('button', { name: /Use in new job/ })).toBeDisabled();
    expect(screen.getByRole('button', { name: /^Remove$/ })).toBeInTheDocument();
    fireEvent.click(within(box).getByRole('button', { name: 'Repair…' }));
    expect(within(await screen.findByRole('dialog', { name: 'Repair foot.stl' })).getByRole('list', { name: 'Suggested files' })).toBeInTheDocument();
  });

  it('shows a file that turned out to be back as there again when its removal is refused', async () => {
    const back = 'foot.stl is back on the disk, so it is not lost any more. Nothing was removed';
    const state = { back: false };
    const list = () => FILES.map(f => (f.id === 1 && state.back ? { ...f, missing: false } : f));
    setup({
      'GET /api/v1/files?sort=updated': list, 'GET /api/v1/files': list,
      'GET /api/v1/files/lost': () => (state.back ? LOST.slice(1) : LOST),
      'DELETE /api/v1/files/1': () => { state.back = true; return new Reply(409, { detail: back }); },
    });
    const alert = vi.spyOn(window, 'alert').mockImplementation(() => {});
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    show();
    fireEvent.click(await screen.findByText('foot.stl'));
    fireEvent.click(await screen.findByRole('button', { name: /^Remove$/ }));
    await waitFor(() => expect(screen.getAllByText('Lost: not on the disk')).toHaveLength(1));
    expect(alert).toHaveBeenCalledWith(back);
    expect(screen.queryByText('File details')).toBeNull();
    vi.restoreAllMocks();
  });

  it('tells what a rescan found', async () => {
    setup({ 'POST /api/v1/files/rescan': { added: 3, moved: 1, missing: 2 } });
    show();
    fireEvent.click(await screen.findByRole('button', { name: /Rescan/ }));
    expect(await screen.findByText('Rescan done: 3 new, 1 found in another place, 2 lost.')).toBeInTheDocument();
  });
});

describe('FilesScreen — duplicates', () => {
  it('lists the copies, deletes the one that is chosen and opens another', async () => {
    const copies = [file(4, 'other.stl', { folder: '/', part_names: ['Foot'] }), file(10, 'copy.stl', { folder: '/C' })];
    const state = { copies };
    const api = setup({
      'GET /api/v1/files/duplicates': () => (state.copies.length > 1 ? [{ content_hash: 'h', size_bytes: 2048, files: state.copies }] : []),
      'DELETE /api/v1/files/10': () => { state.copies = [copies[0]!]; return { deleted: 10, deleted_versions: [] }; },
      'GET /api/v1/files/4/parts': [], 'GET /api/v1/library/files/4/origin': { origin: null }, 'GET /api/v1/files/4/links': { prints: [], printed_by: [], completed_jobs: 0 },
    }, []);
    show();
    fireEvent.click(screen.getByRole('button', { name: 'Lost & duplicates' }));
    const group = await screen.findByRole('group', { name: '2 copies of other.stl' });
    expect(within(group).getByText('part: Foot')).toBeInTheDocument();
    fireEvent.click(within(group).getByRole('button', { name: 'Delete /C/copy.stl' }));
    fireEvent.click(within(screen.getByRole('group', { name: 'Delete “/C/copy.stl” from the disk?' })).getByRole('button', { name: 'Delete' }));
    expect(await screen.findByText('No duplicates')).toBeInTheDocument();
    expect(api.changes().map(c => c[1])).toEqual(['/api/v1/files/10']);
  });

  it('opens a copy in the library', async () => {
    setup({ 'GET /api/v1/files/duplicates': [{ content_hash: 'h', size_bytes: 1, files: [OTHER, file(10, 'copy.stl')] }],
      'GET /api/v1/files/4/parts': [], 'GET /api/v1/library/files/4/origin': { origin: null }, 'GET /api/v1/files/4/links': { prints: [], printed_by: [], completed_jobs: 0 } }, []);
    show();
    fireEvent.click(screen.getByRole('button', { name: 'Lost & duplicates' }));
    fireEvent.click(await screen.findByRole('button', { name: '/other.stl' }));
    expect(await screen.findByText('File details')).toBeInTheDocument();
  });
});
