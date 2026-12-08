import { describe, it, expect, afterEach, vi } from 'vitest';
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react';
import { FileLinksCard } from './FileLinksCard';
import { stubFetch, Reply } from '../test/fetchStub';
import type { FileId } from '../api/ids';

// BIZ-392: link a pre-sliced file to the library models it prints.

const id = (n: number) => n as FileId;
const GCODE = { id: id(7), kind: 'gcode' as const };
const MODEL = { id: id(1), kind: 'stl' as const };
const lib = (n: number, name: string) => ({ id: n, original_filename: name, kind: 'stl' });
const links = (prints: { file_id: number; filename: string }[], completed = 0) =>
  ({ prints: prints.map(p => ({ ...p, completed_jobs: 0 })), printed_by: [], completed_jobs: completed });

afterEach(() => vi.unstubAllGlobals());

describe('FileLinksCard', () => {
  it('links a suggested model and lists it with the file’s completed jobs', async () => {
    let saved: unknown = null;
    stubFetch({
      'GET /api/v1/files/7/links': links([], 2),
      'GET /api/v1/files/7/link-suggestions': () => (saved ? [] : [{ file_id: 1, filename: 'Benchy.stl', reason: 'object' }]),
      'GET /api/v1/files?kind=models': [lib(1, 'Benchy.stl'), lib(2, 'Cube.stl')],
      'PUT /api/v1/files/7/links': ({ body }: { body: unknown }) => { saved = body; return links([{ file_id: 1, filename: 'Benchy.stl' }], 2); },
    });
    render(<FileLinksCard file={GCODE} />);

    expect(await screen.findByText('2 completed jobs')).toBeTruthy();
    expect(screen.getByText(/on the plate/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Link Benchy.stl' }));

    expect(await screen.findByRole('button', { name: 'Unlink Benchy.stl' })).toBeTruthy();
    expect(saved).toEqual({ model_file_ids: [1] });
    expect(screen.queryByRole('button', { name: 'Link Benchy.stl' })).toBeNull();
    expect([...screen.getByRole('combobox', { name: 'Link another model' }).querySelectorAll('option')].map(o => o.textContent))
      .toEqual(['Link another model…', 'Cube.stl']);                       // a linked model isn't offered again
  });

  it('unlinks a model and adds one by hand, keeping the rest of the set', async () => {
    const puts: unknown[] = [];
    stubFetch({
      'GET /api/v1/files/7/links': links([{ file_id: 1, filename: 'Benchy.stl' }, { file_id: 3, filename: 'Gear.stl' }]),
      'GET /api/v1/files/7/link-suggestions': [],
      'GET /api/v1/files?kind=models': [lib(1, 'Benchy.stl'), lib(2, 'Cube.stl'), lib(3, 'Gear.stl')],
      'PUT /api/v1/files/7/links': ({ body }: { body: { model_file_ids: number[] } }) => {
        puts.push(body);
        const names: Record<number, string> = { 1: 'Benchy.stl', 2: 'Cube.stl', 3: 'Gear.stl' };
        return links(body.model_file_ids.map(i => ({ file_id: i, filename: names[i]! })));
      },
    });
    render(<FileLinksCard file={GCODE} />);

    fireEvent.click(await screen.findByRole('button', { name: 'Unlink Benchy.stl' }));
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Unlink Benchy.stl' })).toBeNull());
    fireEvent.change(screen.getByRole('combobox', { name: 'Link another model' }), { target: { value: '2' } });

    expect(await screen.findByRole('button', { name: 'Unlink Cube.stl' })).toBeTruthy();
    expect(puts).toEqual([{ model_file_ids: [3] }, { model_file_ids: [3, 2] }]);
  });

  it('shows why a link was refused', async () => {
    stubFetch({
      'GET /api/v1/files/7/links': links([]),
      'GET /api/v1/files/7/link-suggestions': [{ file_id: 1, filename: 'Benchy.stl', reason: 'filename' }],
      'GET /api/v1/files?kind=models': [],
      'PUT /api/v1/files/7/links': new Reply(422, { detail: 'File 1 is pre-sliced, not a model' }),
    });
    render(<FileLinksCard file={GCODE} />);

    fireEvent.click(await screen.findByRole('button', { name: 'Link Benchy.stl' }));

    expect((await screen.findByRole('alert')).textContent).toMatch(/pre-sliced, not a model/);
  });

  it('on a model lists the files that print it with the jobs counted for it, and hides when there are none', async () => {
    stubFetch({
      'GET /api/v1/files/1/links': { prints: [], completed_jobs: 5,
                                    printed_by: [{ file_id: 7, filename: 'history_plate.gcode', completed_jobs: 3 }] },
    });
    const { unmount } = render(<FileLinksCard file={MODEL} />);
    expect(await screen.findByText('history_plate.gcode')).toBeTruthy();
    expect(screen.getByText('5 completed jobs in all')).toBeTruthy();
    expect(screen.getByText('3 completed jobs')).toBeTruthy();
    unmount();

    stubFetch({ 'GET /api/v1/files/1/links': { prints: [], printed_by: [], completed_jobs: 0 } });
    render(<FileLinksCard file={MODEL} />);
    await waitFor(() => expect(vi.mocked(fetch)).toHaveBeenCalled());
    await act(async () => {});                                               // let the load settle before asserting absence
    await act(async () => {});
    expect(screen.queryByTestId('file-links')).toBeNull();
    expect(screen.queryByText('Printed by')).toBeNull();
  });

  it('keeps showing the links when the suggestions cannot be read', async () => {
    stubFetch({
      'GET /api/v1/files/7/links': links([{ file_id: 1, filename: 'Benchy.stl' }], 1),
      'GET /api/v1/files/7/link-suggestions': new Reply(500, { detail: 'store error' }),
      'GET /api/v1/files?kind=models': [lib(2, 'Cube.stl')],
      'PUT /api/v1/files/7/links': links([{ file_id: 1, filename: 'Benchy.stl' }, { file_id: 2, filename: 'Cube.stl' }], 1),
    });
    render(<FileLinksCard file={GCODE} />);

    expect(await screen.findByRole('button', { name: 'Unlink Benchy.stl' })).toBeTruthy();
    expect(screen.queryByRole('alert')).toBeNull();
    fireEvent.change(await screen.findByRole('combobox', { name: 'Link another model' }), { target: { value: '2' } });

    expect(await screen.findByRole('button', { name: 'Unlink Cube.stl' })).toBeTruthy();
    await act(async () => {});
    expect(screen.queryByRole('alert')).toBeNull();                          // the save went through: no "could not save"
  });
});
