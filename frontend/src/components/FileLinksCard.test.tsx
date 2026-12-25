import { describe, it, expect, afterEach, vi } from 'vitest';
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react';
import { FileLinksCard } from './FileLinksCard';
import { stubFetch, Reply } from '../test/fetchStub';
import type { FileId } from '../api/ids';

// BIZ-392: link a pre-sliced file to the library models it prints.

const id = (n: number) => n as FileId;
const GCODE = { id: id(7), kind: 'gcode' as const };
const MODEL = { id: id(1), kind: 'stl' as const };
const lib = (n: number, name: string, kind = 'stl', plate_count = 1) => ({ id: n, original_filename: name, kind, plate_count });
type P = { file_id: number; filename: string; target_kind?: string; target_ref?: string | null; target_label?: string | null };
const links = (prints: P[], completed = 0) => ({
  prints: prints.map(p => ({ target_kind: 'file', target_ref: null, target_label: null, ...p, completed_jobs: 0 })),
  printed_by: [], completed_jobs: completed,
});
const names: Record<number, string> = { 1: 'Benchy.stl', 2: 'Cube.stl', 3: 'Gear.stl', 4: 'Kit.3mf' };
type T = { model_file_id: number; target_kind?: string; target_ref?: string | null };
const echo = (body: { links: T[] }) => links(body.links.map(t => ({
  file_id: t.model_file_id, filename: names[t.model_file_id]!, target_kind: t.target_kind ?? 'file', target_ref: t.target_ref ?? null,
  target_label: t.target_kind === '3mf_plate' ? `Plate ${t.target_ref}` : t.target_kind === '3mf_object' ? 'Gear' : null,
})));

afterEach(() => vi.unstubAllGlobals());

describe('FileLinksCard', () => {
  it('links a suggested model and lists it with the file’s completed jobs', async () => {
    let saved: unknown = null;
    stubFetch({
      'GET /api/v1/files/7/links': links([], 2),
      'GET /api/v1/files/7/link-suggestions': () => (saved ? [] : [{ file_id: 1, filename: 'Benchy.stl', reason: 'object', needs_part: false }]),
      'GET /api/v1/files?kind=models': [lib(1, 'Benchy.stl'), lib(2, 'Cube.stl'), { ...lib(3, 'Lost.stl'), missing: true }],
      'PUT /api/v1/files/7/links': ({ body }: { body: unknown }) => { saved = body; return links([{ file_id: 1, filename: 'Benchy.stl' }], 2); },
    });
    render(<FileLinksCard file={GCODE} />);

    expect(await screen.findByText('2 completed jobs')).toBeTruthy();
    expect(screen.getByText(/on the plate/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Link Benchy.stl' }));

    expect(await screen.findByRole('button', { name: 'Unlink Benchy.stl' })).toBeTruthy();
    expect(saved).toEqual({ links: [{ model_file_id: 1 }] });
    expect(screen.queryByRole('button', { name: 'Link Benchy.stl' })).toBeNull();
    expect([...screen.getByRole('combobox', { name: 'Link another model' }).querySelectorAll('option')].map(o => o.textContent))
      .toEqual(['Link another model…', 'Cube.stl']);                       // nor a linked model again, nor a lost one
  });

  it('unlinks a model and adds one by hand, keeping the rest of the set', async () => {
    const puts: unknown[] = [];
    stubFetch({
      'GET /api/v1/files/7/links': links([{ file_id: 1, filename: 'Benchy.stl' }, { file_id: 3, filename: 'Gear.stl' }]),
      'GET /api/v1/files/7/link-suggestions': [],
      'GET /api/v1/files?kind=models': [lib(1, 'Benchy.stl'), lib(2, 'Cube.stl'), lib(3, 'Gear.stl')],
      'PUT /api/v1/files/7/links': ({ body }: { body: { links: T[] } }) => { puts.push(body); return echo(body); },
    });
    render(<FileLinksCard file={GCODE} />);

    fireEvent.click(await screen.findByRole('button', { name: 'Unlink Benchy.stl' }));
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Unlink Benchy.stl' })).toBeNull());
    fireEvent.change(screen.getByRole('combobox', { name: 'Link another model' }), { target: { value: '2' } });

    expect(await screen.findByRole('button', { name: 'Unlink Cube.stl' })).toBeTruthy();
    const whole = (i: number) => ({ model_file_id: i, target_kind: 'file', target_ref: null });
    expect(puts).toEqual([{ links: [whole(3)] }, { links: [whole(3), { model_file_id: 2 }] }]);
  });

  it('shows why a link was refused', async () => {
    stubFetch({
      'GET /api/v1/files/7/links': links([]),
      'GET /api/v1/files/7/link-suggestions': [{ file_id: 1, filename: 'Benchy.stl', reason: 'filename', needs_part: false }],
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
                                    printed_by: [{ file_id: 7, filename: 'history_plate.gcode', removed: true, completed_jobs: 3,
                                                   target_kind: 'file', target_ref: null, target_label: null }] },
    });
    const { unmount } = render(<FileLinksCard file={MODEL} />);
    expect((await screen.findByText('history_plate.gcode')).textContent).toBe('history_plate.gcode (file deleted)');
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

  it('asks which plate or object of a 3MF the file prints before linking it, and links two parts of one 3MF', async () => {
    const puts: { links: T[] }[] = [];
    stubFetch({
      'GET /api/v1/files/7/links': links([]),
      'GET /api/v1/files/7/link-suggestions': [{ file_id: 4, filename: 'Kit.3mf', reason: 'filename', needs_part: true }],
      'GET /api/v1/files?kind=models': [lib(4, 'Kit.3mf', '3mf', 2)],
      'GET /api/v1/files/4/objects': [{ id: '8', name: 'Gear', instances: 2 }],
      'PUT /api/v1/files/7/links': ({ body }: { body: { links: T[] } }) => { puts.push(body); return echo(body); },
    });
    render(<FileLinksCard file={GCODE} />);

    fireEvent.click(await screen.findByRole('button', { name: 'Link Kit.3mf' }));
    expect(puts).toEqual([]);                                                  // nothing saved until a part is chosen
    const pick = await screen.findByRole('combobox', { name: 'Part of Kit.3mf' });
    await waitFor(() => expect(pick.querySelectorAll('option')).toHaveLength(3));
    expect([...pick.querySelectorAll('option')].map(o => o.textContent)).toEqual(['Plate 1', 'Plate 2', 'Object: Gear']);
    fireEvent.change(pick, { target: { value: 'p:2' } });
    fireEvent.click(screen.getByRole('button', { name: 'Link part' }));

    expect(await screen.findByRole('button', { name: 'Unlink Kit.3mf · Plate 2' })).toBeTruthy();
    expect(screen.queryByTestId('link-part')).toBeNull();
    // the same 3MF stays offered by hand, for another of its parts
    fireEvent.change(screen.getByRole('combobox', { name: 'Link another model' }), { target: { value: '4' } });
    const again = await screen.findByRole('combobox', { name: 'Part of Kit.3mf' });
    await waitFor(() => expect(again.querySelectorAll('option')).toHaveLength(3));
    fireEvent.change(again, { target: { value: 'o:8' } });
    fireEvent.click(screen.getByRole('button', { name: 'Link part' }));

    expect(await screen.findByRole('button', { name: 'Unlink Kit.3mf · Gear' })).toBeTruthy();
    expect(puts).toEqual([
      { links: [{ model_file_id: 4, target_kind: '3mf_plate', target_ref: '2' }] },
      { links: [{ model_file_id: 4, target_kind: '3mf_plate', target_ref: '2' }, { model_file_id: 4, target_kind: '3mf_object', target_ref: '8' }] },
    ]);
  });

  it('flags a whole-file 3MF link from before parts and sends it back unchanged', async () => {
    const puts: { links: T[] }[] = [];
    stubFetch({
      'GET /api/v1/files/7/links': links([{ file_id: 4, filename: 'Kit.3mf' }]),
      'GET /api/v1/files/7/link-suggestions': [],
      'GET /api/v1/files?kind=models': [lib(2, 'Cube.stl')],
      'PUT /api/v1/files/7/links': ({ body }: { body: { links: T[] } }) => { puts.push(body); return echo(body); },
    });
    render(<FileLinksCard file={GCODE} />);

    expect(await screen.findByText(/whole file: unlink and link it again/)).toBeTruthy();
    fireEvent.change(screen.getByRole('combobox', { name: 'Link another model' }), { target: { value: '2' } });

    expect(await screen.findByRole('button', { name: 'Unlink Cube.stl' })).toBeTruthy();
    expect(puts).toEqual([{ links: [{ model_file_id: 4, target_kind: 'file', target_ref: null }, { model_file_id: 2 }] }]);
  });

  it('names the part on a model’s printed-by list', async () => {
    stubFetch({
      'GET /api/v1/files/4/links': { prints: [], completed_jobs: 3, printed_by: [
        { file_id: 7, filename: 'kit.gcode', completed_jobs: 3, target_kind: '3mf_object', target_ref: '8', target_label: 'Gear' }] },
    });
    render(<FileLinksCard file={{ id: id(4), kind: '3mf' }} />);
    expect(await screen.findByText('kit.gcode · Gear')).toBeTruthy();
  });

  it('unlinks one part of a 3MF and keeps its other part', async () => {
    const puts: { links: T[] }[] = [];
    stubFetch({
      'GET /api/v1/files/7/links': links([
        { file_id: 4, filename: 'Kit.3mf', target_kind: '3mf_plate', target_ref: '2', target_label: 'Plate 2' },
        { file_id: 4, filename: 'Kit.3mf', target_kind: '3mf_object', target_ref: '8', target_label: 'Gear' }]),
      'GET /api/v1/files/7/link-suggestions': [],
      'GET /api/v1/files?kind=models': [],
      'PUT /api/v1/files/7/links': ({ body }: { body: { links: T[] } }) => { puts.push(body); return echo(body); },
    });
    render(<FileLinksCard file={GCODE} />);

    fireEvent.click(await screen.findByRole('button', { name: 'Unlink Kit.3mf · Plate 2' }));

    await waitFor(() => expect(screen.queryByRole('button', { name: 'Unlink Kit.3mf · Plate 2' })).toBeNull());
    expect(screen.getByRole('button', { name: 'Unlink Kit.3mf · Gear' })).toBeTruthy();
    expect(puts).toEqual([{ links: [{ model_file_id: 4, target_kind: '3mf_object', target_ref: '8' }] }]);
  });
});
