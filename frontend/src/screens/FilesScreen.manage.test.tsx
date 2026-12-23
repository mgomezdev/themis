import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { Reply, stubFetch } from '../test/fetchStub';
import { FilesScreen } from './FilesScreen';

const file = (id: number, name: string, over: object = {}) => ({
  id, original_filename: name, relative_path: name, folder: '/Customers/Vela', size_bytes: 2048, plate_count: 1, uploaded_at: '2026-06-01T10:00:00Z',
  missing: false, kind: name.endsWith('.stl') ? 'stl' : '3mf', tags: [], part_names: [], thumbnail_url: null, plate_thumbnails: [],
  sliced_version_count: 0, sliced_version: null, eligibility: null, ...over,
});
const FILES = [file(1, 'arm.stl', { part_names: ['Left arm'] }), file(2, 'kit.3mf', { plate_count: 2 })];
const folder = (name: string, path: string, count: number, children: object = {}, others = 0) => ({ name, path, count, others, children });
const DIRS = folder('All files', '', 2, {
  Customers: folder('Customers', '/Customers', 2, { Vela: folder('Vela', '/Customers/Vela', 2), Old: folder('Old', '/Customers/Old', 0) }),
});

function setup(over: Record<string, unknown> = {}) {
  const inFolder = (path: string) => `GET /api/v1/files?folder=${encodeURIComponent(path)}&sort=updated`;
  return stubFetch({
    'GET /api/v1/files?sort=updated': FILES, [inFolder('/Customers')]: FILES, [inFolder('/Customers/Vela')]: FILES, [inFolder('/Customers/Old')]: [],
    'GET /api/v1/files/dirs': DIRS, 'GET /api/v1/tags': [],
    'GET /api/v1/files/1/parts': [{ target_kind: 'file', target_ref: null, target_label: null, name: 'Left arm', part_id: 1 }],
    'GET /api/v1/files/part-names': ['Left arm'],
    'GET /api/v1/library/files/1/origin': { origin: null },
    'GET /api/v1/files/1/links': { prints: [], printed_by: [], completed_jobs: 0 },
    ...over,
  });
}
const open = async () => {
  render(<MemoryRouter><FilesScreen /></MemoryRouter>);
  await screen.findByLabelText('Select arm.stl');
};

beforeEach(() => { localStorage.clear(); });

describe('FilesScreen — deleting a folder from its row', () => {
  it('confirms in place, deletes that folder and leaves the one on screen open', async () => {
    const api = setup({ 'DELETE /api/v1/files/folders?path=%2FCustomers%2FOld': { deleted: '/Customers/Old' } });
    await open();
    fireEvent.click(await screen.findByRole('button', { name: /^Customers/ }));
    fireEvent.click(await screen.findByRole('button', { name: /^Vela/ }));

    fireEvent.click(screen.getByRole('button', { name: 'Delete folder Old' }));
    const deletes = () => api.calls.filter(c => c.method === 'DELETE');
    expect(deletes()).toEqual([]);                                       // only asked so far
    fireEvent.click(within(screen.getByRole('group', { name: 'Delete “Old”?' })).getByRole('button', { name: 'Delete' }));

    await waitFor(() => expect(deletes()).toHaveLength(1));
    await act(async () => {});
    expect(screen.getByText('Customers / Vela')).toBeInTheDocument();
  });

  it('beside the title, deletes the open folder and goes back to the library root', async () => {
    const api = setup({ 'DELETE /api/v1/files/folders?path=%2FCustomers%2FOld': { deleted: '/Customers/Old' } });
    await open();
    fireEvent.click(await screen.findByRole('button', { name: /^Customers/ }));
    fireEvent.click(await screen.findByRole('button', { name: /^Old/ }));
    fireEvent.click(screen.getByRole('button', { name: 'Delete this folder' }));
    fireEvent.click(screen.getByRole('button', { name: 'Delete' }));
    await waitFor(() => expect(screen.queryByText('Customers / Old')).not.toBeInTheDocument());
    expect(api.calls.filter(c => c.method === 'DELETE')).toHaveLength(1);
  });

  it('counts files Themis does not list as contents too, so it never offers a delete that cannot work', async () => {
    const api = setup({ 'GET /api/v1/files/dirs': folder('All files', '', 2, { Docs: folder('Docs', '/Docs', 0, {}, 1) }) });
    await open();
    fireEvent.click(await screen.findByRole('button', { name: 'Delete folder Docs' }));
    expect(screen.getByRole('status')).toHaveTextContent("Not empty. Move or delete its 1 file on the disk that Themis doesn't list first.");
    expect(screen.queryByRole('group', { name: /Delete “/ })).not.toBeInTheDocument();
    expect(api.calls.filter(c => c.method === 'DELETE')).toEqual([]);
  });

  it('says what is still inside instead of asking to delete a folder that is not empty', async () => {
    const api = setup();
    await open();
    fireEvent.click(await screen.findByRole('button', { name: 'Delete folder Customers' }));
    expect(screen.getByRole('status')).toHaveTextContent('Not empty. Move or delete its 2 files and 2 subfolders first.');
    expect(screen.queryByRole('group', { name: /Delete “/ })).not.toBeInTheDocument();
    expect(api.calls.filter(c => c.method === 'DELETE')).toEqual([]);
  });
});

describe('FilesScreen — select all', () => {
  it('is there before anything is selected, and selects and clears every file', async () => {
    setup();
    await open();
    const all = screen.getByRole('checkbox', { name: 'Select all' });
    const boxes = () => ['arm.stl', 'kit.3mf'].map(n => screen.getByLabelText<HTMLInputElement>(`Select ${n}`).checked);
    expect(all).not.toBeChecked();
    for (const name of ['Move selected', 'Delete selected', 'Clear selection']) expect(screen.getByRole('button', { name })).toBeDisabled();

    fireEvent.click(all);
    expect(boxes()).toEqual([true, true]);
    expect(screen.getByText('2 selected')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Move selected' })).toBeEnabled();

    fireEvent.click(screen.getByLabelText('Select arm.stl'));             // some, not all: the next click selects the rest
    expect((all as HTMLInputElement).indeterminate).toBe(true);
    fireEvent.click(all);
    expect(boxes()).toEqual([true, true]);
    fireEvent.click(all);
    expect(boxes()).toEqual([false, false]);
  });
});

describe('FilesScreen — list view', () => {
  it('shows one row per file with its details, keeps the selection, opens a file, and is remembered', async () => {
    setup();
    await open();
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
    fireEvent.click(screen.getByLabelText('Select kit.3mf'));
    fireEvent.click(screen.getByRole('button', { name: 'List view' }));

    const table = screen.getByRole('table');
    expect(within(table).getAllByRole('columnheader').map(h => h.textContent)).toEqual(['', 'Name', 'Part', 'Folder', 'Size', 'Plates', 'Added', 'Tags']);
    const row = within(table).getByRole('button', { name: 'arm.stl' }).closest('tr')!;
    const cells = within(row).getAllByRole('cell').map(c => c.textContent);
    expect(cells.slice(2, 6)).toEqual(['Left arm', '/Customers/Vela', '2.0 KB', '1']);
    expect(cells[6]).toContain('2026');
    expect(screen.getByLabelText('Select kit.3mf')).toBeChecked();

    fireEvent.click(screen.getByLabelText('Select arm.stl'));             // ticking a row doesn't open it
    expect(screen.queryByText('File details')).not.toBeInTheDocument();
    fireEvent.click(within(table).getByRole('button', { name: 'arm.stl' }));
    expect(await screen.findByText('File details')).toBeInTheDocument();
    expect(await screen.findByLabelText('Part name')).toHaveValue('Left arm');
  });

  it('opens in the view used last', async () => {
    setup();
    localStorage.setItem('themis-files-view', 'list');
    await open();
    expect(screen.getByRole('table')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Grid view' }));
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
    expect(localStorage.getItem('themis-files-view')).toBe('grid');
  });
});

it('shows why a folder could not be deleted', async () => {
  const alert = vi.fn();
  vi.stubGlobal('alert', alert);
  setup({ 'DELETE /api/v1/files/folders?path=%2FCustomers%2FOld': new Reply(409, { detail: 'Folder is not empty. Remove what is in it first: manual.pdf' }) });
  await open();
  fireEvent.click(await screen.findByRole('button', { name: /^Customers/ }));
  fireEvent.click(await screen.findByRole('button', { name: 'Delete folder Old' }));
  fireEvent.click(screen.getByRole('button', { name: 'Delete' }));
  await waitFor(() => expect(alert).toHaveBeenCalledWith('Folder is not empty. Remove what is in it first: manual.pdf'));
  expect(screen.getByRole('button', { name: 'Delete folder Old' })).toBeInTheDocument();
});
