import { describe, it, expect, vi, beforeEach, afterEach, type MockInstance } from 'vitest';
import { thumbSrcs } from '../test/printerThumbs';
import { render, screen, within, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { PrinterFilesScreen } from './PrinterFilesScreen';
import { stubFetch, Reply } from '../test/fetchStub';

const file = (over: object) => ({
  id: 'x', name: 'x', size: 1024, modified_at: '2025-10-01T00:00:00+00:00', is_dir: false, metadata: null, printable: true, ...over,
});

const ATLAS = {
  printer_id: 1, printer_name: 'Atlas', error: null, can_delete: true, can_download: true,
  files: [
    file({ id: 'sub', name: 'sub', is_dir: true, printable: false, size: 0 }),
    file({ id: 'part.gcode', name: 'part.gcode', size: 2048, metadata: { estimated_seconds: 3720, filament_grams: 3.54 } }),
    file({ id: 'model.3mf', name: 'model.3mf', size: 3 * 1024 * 1024 }),
    file({ id: 'plate.gcode.3mf', name: 'plate.gcode.3mf' }),
    file({ id: 'readme.txt', name: 'readme.txt', printable: false }),
  ],
};
const BOREALIS = { printer_id: 2, printer_name: 'Borealis', error: 'Printer not connected', can_delete: false, can_download: false, files: [] };
const CIRRUS = {
  printer_id: 3, printer_name: 'Cirrus', error: null, can_delete: false, can_download: false,
  files: [file({ id: 'c.gcode', name: 'c.gcode' }), file({ id: 'c.3mf', name: 'c.3mf' })],
};

let confirm: MockInstance<(message?: string) => boolean>;
beforeEach(() => { confirm = vi.spyOn(window, 'confirm').mockReturnValue(true); });
afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });

const section = (id: number) => within(screen.getByTestId(`printer-files-${id}`));

describe('PrinterFilesScreen', () => {
  it('lists every printer with its files, size, print time and filament, and surfaces a printer error', async () => {
    stubFetch({ 'GET /api/v1/printers/files/all': { printers: [ATLAS, BOREALIS, CIRRUS] } });
    render(<PrinterFilesScreen />);

    expect(await screen.findByTestId('printer-files-1')).toBeTruthy();
    const atlas = section(1);
    expect(atlas.getByText('part.gcode')).toBeTruthy();
    expect(atlas.getByText('2.0 KB')).toBeTruthy();
    expect(atlas.getByText('1h 2m · 3.5 g')).toBeTruthy();                   // 3720 s, 3.54 g
    expect(atlas.getByText('3.0 MB')).toBeTruthy();
    expect(section(2).getByText('Printer not connected')).toBeTruthy();
    expect(section(3).getByText('c.gcode')).toBeTruthy();
    expect(thumbSrcs()).toEqual(['/api/v1/printers/1/image', '/api/v1/printers/2/image', '/api/v1/printers/3/image']);
  });

  it('only offers the actions the printer and file allow', async () => {
    stubFetch({ 'GET /api/v1/printers/files/all': { printers: [ATLAS, CIRRUS] } });
    render(<PrinterFilesScreen />);
    await screen.findByTestId('printer-files-1');

    expect(section(1).getByRole('button', { name: 'Print part.gcode' })).toBeTruthy();
    expect(section(1).getByRole('button', { name: 'Delete part.gcode' })).toBeTruthy();
    expect(section(1).getByRole('button', { name: 'Add model.3mf to library' })).toBeTruthy();
    expect(section(1).getByRole('button', { name: 'Add part.gcode to library' })).toBeTruthy();     // past sliced output can (BIZ-392)
    expect(section(1).getByRole('button', { name: 'Add part.gcode to a project' })).toBeTruthy();
    expect(section(1).queryByRole('button', { name: 'Print readme.txt' })).toBeNull();               // not printable
    expect(section(1).queryByRole('button', { name: 'Add readme.txt to library' })).toBeNull();
    expect(section(1).queryByRole('button', { name: 'Add readme.txt to a project' })).toBeNull();
    expect(section(1).getByRole('button', { name: 'Delete readme.txt' })).toBeTruthy();                // anything can be deleted
    expect(section(3).queryByRole('button', { name: /Delete|library|project/ })).toBeNull();                 // no delete/download caps
    expect(section(3).getByRole('button', { name: 'Print c.3mf' })).toBeTruthy();
  });

  it('filters files by name across printers but keeps directories', async () => {
    const user = userEvent.setup();
    stubFetch({ 'GET /api/v1/printers/files/all': { printers: [ATLAS, CIRRUS] } });
    render(<PrinterFilesScreen />);
    await screen.findByTestId('printer-files-1');

    await user.type(screen.getByLabelText('Filter files'), 'model');

    expect(section(1).getByText('model.3mf')).toBeTruthy();
    expect(section(1).queryByText('part.gcode')).toBeNull();
    expect(section(1).getByRole('button', { name: /sub/ })).toBeTruthy();
    expect(section(3).getByText('No files match the filter.')).toBeTruthy();
  });

  it('prints only after confirmation, and reports the result', async () => {
    const user = userEvent.setup();
    const { calls } = stubFetch({
      'GET /api/v1/printers/files/all': { printers: [ATLAS] },
      'POST /api/v1/printers/1/files/print': { ok: true },
    });
    render(<PrinterFilesScreen />);
    await screen.findByTestId('printer-files-1');

    confirm.mockReturnValueOnce(false);
    await user.click(section(1).getByRole('button', { name: 'Print part.gcode' }));
    expect(calls.some(c => c.method === 'POST')).toBe(false);

    await user.click(section(1).getByRole('button', { name: 'Print part.gcode' }));
    expect(confirm).toHaveBeenLastCalledWith(expect.stringContaining('bypasses the queue'));
    await waitFor(() => expect(calls.find(c => c.method === 'POST')?.body).toEqual({ file_id: 'part.gcode' }));
    expect((await screen.findByRole('status')).textContent).toBe('Started part.gcode — Atlas');
  });

  it('shows the server\'s reason when a print is refused', async () => {
    const user = userEvent.setup();
    stubFetch({
      'GET /api/v1/printers/files/all': { printers: [ATLAS] },
      'POST /api/v1/printers/1/files/print': new Reply(409, { detail: 'The previous plate has not been cleared; mark the printer ready first' }),
    });
    render(<PrinterFilesScreen />);
    await screen.findByTestId('printer-files-1');

    await user.click(section(1).getByRole('button', { name: 'Print part.gcode' }));

    expect((await screen.findByRole('alert')).textContent).toMatch(/previous plate has not been cleared/);
  });

  it('deletes after confirmation and re-reads that printer\'s directory', async () => {
    const user = userEvent.setup();
    let listings = 0;
    const { calls } = stubFetch({
      'GET /api/v1/printers/files/all': { printers: [ATLAS] },
      'DELETE /api/v1/printers/1/files?file_id=part.gcode': { ok: true },
      'GET /api/v1/printers/1/files?directory=%2F': () => {
        listings++;
        return { printer_id: 1, directory: '/', can_delete: true, can_download: true, files: ATLAS.files.filter(f => f.id !== 'part.gcode') };
      },
    });
    render(<PrinterFilesScreen />);
    await screen.findByTestId('printer-files-1');

    await user.click(section(1).getByRole('button', { name: 'Delete part.gcode' }));

    await waitFor(() => expect(section(1).queryByText('part.gcode')).toBeNull());
    expect(confirm).toHaveBeenCalledWith(expect.stringContaining('cannot be undone'));
    expect(listings).toBe(1);
    expect(calls.filter(c => c.method === 'DELETE')).toHaveLength(1);
  });

  it('copies a .3mf into the library', async () => {
    const user = userEvent.setup();
    const { calls } = stubFetch({
      'GET /api/v1/printers/files/all': { printers: [ATLAS] },
      'POST /api/v1/printers/1/files/to-library': { id: 9, original_filename: 'model.3mf' },
    });
    render(<PrinterFilesScreen />);
    await screen.findByTestId('printer-files-1');

    await user.click(section(1).getByRole('button', { name: 'Add model.3mf to library' }));

    await waitFor(() => expect(calls.find(c => c.url.endsWith('/to-library'))?.body).toEqual({ file_id: 'model.3mf' }));
    expect((await screen.findByRole('status')).textContent).toBe('Added model.3mf to the library — Atlas');
  });

  it('offers "to library" for models and sliced output, not for other files', async () => {
    stubFetch({ 'GET /api/v1/printers/files/all': { printers: [ATLAS] } });
    render(<PrinterFilesScreen />);
    await screen.findByTestId('printer-files-1');
    expect(section(1).getByRole('button', { name: 'Add model.3mf to library' })).toBeTruthy();
    expect(section(1).getByRole('button', { name: 'Add plate.gcode.3mf to library' })).toBeTruthy();
    expect(section(1).queryByRole('button', { name: 'Add readme.txt to library' })).toBeNull();
  });

  it('adds a past print to a new project: copies it to the library, creates the project, adds the item', async () => {
    const user = userEvent.setup();
    const { calls } = stubFetch({
      'GET /api/v1/printers/files/all': { printers: [ATLAS] },
      'GET /api/v1/projects': [],
      'POST /api/v1/printers/1/files/to-library': { id: 9, original_filename: 'part.gcode' },
      'POST /api/v1/projects': { id: 42, name: 'Reprints' },
      'POST /api/v1/projects/42/items': { id: 1 },
    });
    render(<PrinterFilesScreen />);
    await screen.findByTestId('printer-files-1');

    await user.click(section(1).getByRole('button', { name: 'Add part.gcode to a project' }));
    const dialog = within(await screen.findByRole('dialog', { name: 'Add to project' }));
    expect(dialog.queryByLabelText('Project')).toBeNull();                  // no open projects: only "new"
    await user.type(dialog.getByLabelText('New project name'), ' Reprints ');
    await user.clear(dialog.getByLabelText('Quantity'));
    await user.type(dialog.getByLabelText('Quantity'), '3');
    await user.click(dialog.getByRole('button', { name: 'Add' }));

    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    const posts = calls.filter(c => c.method === 'POST');
    expect(posts.map(c => c.url.replace(/^.*\/api\/v1/, ''))).toEqual(['/printers/1/files/to-library', '/projects', '/projects/42/items']);
    expect(posts.map(c => c.body)).toEqual([{ file_id: 'part.gcode' }, { name: 'Reprints' }, { file_id: 9, quantity: 3 }]);
    expect((await screen.findByRole('status')).textContent).toBe('Added part.gcode to new project Reprints — Atlas');
  });

  it('a retry after a failed add reuses the project the first attempt created', async () => {
    const user = userEvent.setup();
    let fail = true;
    const { calls } = stubFetch({
      'GET /api/v1/printers/files/all': { printers: [ATLAS] },
      'GET /api/v1/projects': [],
      'POST /api/v1/printers/1/files/to-library': { id: 9, original_filename: 'part.gcode' },
      'POST /api/v1/projects': { id: 42, name: 'Reprints' },
      'POST /api/v1/projects/42/items': () => (fail ? new Reply(422, { detail: 'nope' }) : { id: 1 }),
    });
    render(<PrinterFilesScreen />);
    await screen.findByTestId('printer-files-1');
    await user.click(section(1).getByRole('button', { name: 'Add part.gcode to a project' }));
    const dialog = within(await screen.findByRole('dialog', { name: 'Add to project' }));
    await user.type(dialog.getByLabelText('New project name'), 'Reprints');
    await user.click(dialog.getByRole('button', { name: 'Add' }));
    expect((await dialog.findByRole('alert')).textContent).toMatch(/nope/);

    fail = false;
    await user.click(dialog.getByRole('button', { name: 'Add' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(calls.filter(c => c.method === 'POST' && c.url.endsWith('/api/v1/projects'))).toHaveLength(1);
    expect(calls.filter(c => c.url.endsWith('/projects/42/items'))).toHaveLength(2);
  });

  it('adds to an existing project, and keeps the dialog open with the reason on failure', async () => {
    const user = userEvent.setup();
    let fail = true;
    const { calls } = stubFetch({
      'GET /api/v1/printers/files/all': { printers: [ATLAS] },
      'GET /api/v1/projects': [{ id: 5, name: 'Open one', items: [] }, { id: 6, name: 'Other', items: [] }],
      'POST /api/v1/printers/1/files/to-library': { id: 9, original_filename: 'model.3mf' },
      'POST /api/v1/projects/5/items': () => (fail ? new Reply(422, { detail: 'nope' }) : { id: 1 }),
    });
    render(<PrinterFilesScreen />);
    await screen.findByTestId('printer-files-1');

    await user.click(section(1).getByRole('button', { name: 'Add model.3mf to a project' }));
    const dialog = within(await screen.findByRole('dialog', { name: 'Add to project' }));
    const select = await dialog.findByLabelText('Project');
    expect(within(select).getByText('Other')).toBeTruthy();
    expect(dialog.getByRole('button', { name: 'Add' })).toHaveProperty('disabled', true);
    await user.selectOptions(select, '5');
    await user.click(dialog.getByRole('button', { name: 'Add' }));

    expect((await dialog.findByRole('alert')).textContent).toMatch(/nope/);
    fail = false;
    await user.click(dialog.getByRole('button', { name: 'Add' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    const adds = calls.filter(c => c.url.endsWith('/projects/5/items'));
    expect(adds[adds.length - 1]?.body).toEqual({ file_id: 9, quantity: 1 });
    expect(calls.some(c => c.method === 'POST' && c.url.endsWith('/api/v1/projects'))).toBe(false);
  });

  it('navigates into a directory and back up', async () => {
    const user = userEvent.setup();
    stubFetch({
      'GET /api/v1/printers/files/all': { printers: [ATLAS] },
      'GET /api/v1/printers/1/files?directory=sub': { printer_id: 1, directory: 'sub', can_delete: true, can_download: true,
        files: [file({ id: 'sub/inner.gcode', name: 'inner.gcode' })] },
      'GET /api/v1/printers/1/files?directory=%2F': { printer_id: 1, directory: '/', can_delete: true, can_download: true, files: ATLAS.files },
    });
    render(<PrinterFilesScreen />);
    await screen.findByTestId('printer-files-1');

    await user.click(section(1).getByRole('button', { name: /sub/ }));
    expect(await section(1).findByText('inner.gcode')).toBeTruthy();
    expect(section(1).getByText('/sub')).toBeTruthy();

    await user.click(section(1).getByRole('button', { name: /Up/ }));
    expect(await section(1).findByText('part.gcode')).toBeTruthy();
  });

  it('says so when no printer can list files', async () => {
    stubFetch({ 'GET /api/v1/printers/files/all': { printers: [] } });
    render(<PrinterFilesScreen />);
    expect(await screen.findByTestId('printer-files-empty')).toBeTruthy();
  });

  it('survives a malformed response and a failed load', async () => {
    stubFetch({ 'GET /api/v1/printers/files/all': {} });
    const { unmount } = render(<PrinterFilesScreen />);
    expect(await screen.findByTestId('printer-files-empty')).toBeTruthy();
    unmount();

    stubFetch({ 'GET /api/v1/printers/files/all': new Reply(500, { detail: 'boom' }) });
    render(<PrinterFilesScreen />);
    expect((await screen.findByRole('alert')).textContent).toMatch(/Could not load printer files: boom/);
  });
});
