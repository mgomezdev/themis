import { act, fireEvent, render as renderBare, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import { asFileId } from '../api/ids';
import { Reply, stubFetch, type Call } from '../test/fetchStub';
import { FilePartsCard } from './FilePartsCard';

const STL = { id: asFileId(1), kind: 'stl' as const, plate_count: 1 };
const KIT = { id: asFileId(2), kind: '3mf' as const, plate_count: 2 };
const render = (ui: React.ReactElement) => renderBare(ui, { wrapper: MemoryRouter });
/** Library ids: one per name. */
const IDS: Record<string, number> = { Lid: 31, Base: 32, 'Left bracket': 33 };
const part = (name: string, target_kind = 'file', target_ref: string | null = null, target_label: string | null = null) =>
  ({ name, target_kind, target_ref, target_label, part_id: IDS[name] ?? 99 });
/** The API's answer to a save: what was sent, with a label for each target. */
const LABELS: Record<string, string> = { '8': 'lid_a', '9': 'lid_b', '10': 'base' };
const echo = (c: Call) => (c.body as { parts: { name: string; target_kind: string; target_ref: string | null }[] }).parts
  .map(p => part(p.name, p.target_kind, p.target_ref, p.target_ref === null ? null : LABELS[p.target_ref] ?? `Plate ${p.target_ref}`));
const OBJECTS = Object.entries(LABELS).map(([id, name]) => ({ id, name, instances: 1 }));

describe('FilePartsCard', () => {
  it('names the part an STL is, offering the names already in use', async () => {
    const api = stubFetch({ 'GET /api/v1/files/1/parts': [], 'GET /api/v1/files/part-names': ['Axle', 'Lid'], 'PUT /api/v1/files/1/parts': echo });
    const onSaved = vi.fn();
    render(<FilePartsCard file={STL} onSaved={onSaved} />);
    const input = await screen.findByLabelText('Part name');
    await waitFor(() => expect([...document.querySelectorAll(`[id="${input.getAttribute('list')}"] option`)].map(o => o.getAttribute('value')))
      .toEqual(['Axle', 'Lid']));
    expect(screen.queryByRole('button', { name: /Save/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('combobox', { name: /Add a plate/ })).not.toBeInTheDocument();       // only a 3MF holds several parts

    fireEvent.change(input, { target: { value: ' Left bracket ' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save part name' }));

    await waitFor(() => expect(onSaved).toHaveBeenCalledTimes(1));
    expect(api.to('PUT', '/api/v1/files/1/parts')[0]!.body).toEqual({ parts: [{ name: 'Left bracket', target_kind: 'file', target_ref: null }] });
    expect(input).toHaveValue('Left bracket');
    expect(screen.queryByRole('button', { name: /Save/ })).not.toBeInTheDocument();
  });

  /** A knob the library already uses, about to get another name in the file details. */
  async function rename(to: string, more: Record<string, unknown> = {}) {
    const api = stubFetch({ 'GET /api/v1/files/1/parts': [part('Lid')], 'GET /api/v1/files/part-names': ['Lid', 'Base'], 'PUT /api/v1/files/1/parts': echo,
      'PATCH /api/v1/parts/31': { id: 31, name: to }, 'GET /api/v1/parts/31': { id: 31, name: 'Lid', files: [] }, ...more });
    render(<FilePartsCard file={STL} />);
    fireEvent.change(await screen.findByLabelText('Part name'), { target: { value: to } });
    fireEvent.click(screen.getByRole('button', { name: 'Save part name' }));
    return api;
  }

  it('asks whether a new name renames the part, and renames it where it is used', async () => {
    const api = await rename('Top lid');
    expect(screen.getByRole('group', { name: 'New name' })).toHaveTextContent('Is “Top lid” the new name of “Lid”, or a different part?');
    expect(api.to('PUT', '/api/v1/files/1/parts')).toHaveLength(0);
    fireEvent.click(screen.getByRole('button', { name: 'Rename the part' }));
    await waitFor(() => expect(api.to('PUT', '/api/v1/files/1/parts')).toHaveLength(1));
    expect(api.to('PATCH', '/api/v1/parts/31').map(c => c.body)).toEqual([{ name: 'Top lid' }]);
    expect(api.calls.findIndex(c => c.method === 'PATCH')).toBeLessThan(api.calls.findIndex(c => c.method === 'PUT'));   // else the PUT adds a part
    expect(screen.queryByRole('group', { name: 'New name' })).not.toBeInTheDocument();
  });

  it('adds a new part when that is what was meant', async () => {
    const api = await rename('Top lid');
    fireEvent.click(screen.getByRole('button', { name: 'Add a new part' }));
    expect(await screen.findByRole('status')).toHaveTextContent('Lid stays in the part library, without a file.');
    expect(api.to('PATCH', '/api/v1/parts/31')).toHaveLength(0);
    expect(api.to('PUT', '/api/v1/files/1/parts')[0]!.body).toEqual({ parts: [{ name: 'Top lid', target_kind: 'file', target_ref: null }] });
  });

  it('moves the file to a part that exists without asking', async () => {
    const api = await rename('base');
    await waitFor(() => expect(api.to('PUT', '/api/v1/files/1/parts')).toHaveLength(1));
    expect(api.to('PATCH', '/api/v1/parts/31')).toHaveLength(0);
  });

  it('corrects the spelling of a part without asking', async () => {
    const api = await rename('LID');
    await waitFor(() => expect(api.to('PUT', '/api/v1/files/1/parts')).toHaveLength(1));
    expect(api.to('PATCH', '/api/v1/parts/31')[0]!.body).toEqual({ name: 'LID' });
  });

  it('changes nothing on the file when the rename is refused', async () => {
    const api = await rename('M3 screw', { 'PATCH /api/v1/parts/31': new Reply(409, { detail: 'There is already a part named “M3 screw”' }) });
    fireEvent.click(screen.getByRole('button', { name: 'Rename the part' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(/^There is already a part named “M3 screw”$/);
    expect(api.to('PUT', '/api/v1/files/1/parts')).toHaveLength(0);
    expect(screen.getByLabelText('Part name')).toHaveValue('M3 screw');
  });

  it('clearing the name takes it off the file', async () => {
    const api = stubFetch({ 'GET /api/v1/files/1/parts': [part('Lid')], 'GET /api/v1/files/part-names': ['Lid'], 'PUT /api/v1/files/1/parts': echo });
    render(<FilePartsCard file={STL} />);
    fireEvent.change(await screen.findByLabelText('Part name'), { target: { value: '' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save part name' }));
    await waitFor(() => expect(api.to('PUT', '/api/v1/files/1/parts')[0]?.body).toEqual({ parts: [] }));
  });

  it('links each part to the library, and says when a part taken off its last file stays there without one', async () => {
    stubFetch({ 'GET /api/v1/files/2/parts': [part('Lid', '3mf_object', '8', 'lid_a'), part('Lid', '3mf_object', '9', 'lid_b'), part('Base', '3mf_object', '10', 'base')],
                'GET /api/v1/files/part-names': [], 'GET /api/v1/files/2/objects': OBJECTS, 'PUT /api/v1/files/2/parts': echo,
                'GET /api/v1/parts/32': { id: 32, name: 'Base', files: [] } });
    render(<FilePartsCard file={KIT} />);
    expect((await screen.findAllByRole('link')).map(a => [a.textContent, a.getAttribute('href')])).toEqual([['Lid', '/parts/31'], ['Base', '/parts/32']]);
    fireEvent.click(screen.getByRole('button', { name: 'Remove Base' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save parts' }));
    expect(await screen.findByRole('status')).toHaveTextContent('Base stays in the part library, without a file.');
  });

  it('says nothing about a part that still has another file', async () => {
    const api = stubFetch({ 'GET /api/v1/files/1/parts': [part('Lid')], 'GET /api/v1/files/part-names': [], 'PUT /api/v1/files/1/parts': echo,
                            'GET /api/v1/parts/31': { id: 31, name: 'Lid', files: [{ file_id: 5 }] } });
    render(<FilePartsCard file={STL} />);
    fireEvent.change(await screen.findByLabelText('Part name'), { target: { value: '' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save part name' }));
    await waitFor(() => expect(api.to('GET', '/api/v1/parts/31')).toHaveLength(1));
    await act(async () => {});
    expect(screen.queryByRole('status')).not.toBeInTheDocument();
    expect(screen.queryByRole('link')).not.toBeInTheDocument();
  });

  it('makes several merged objects of a 3MF one part, beside another part', async () => {
    const api = stubFetch({ 'GET /api/v1/files/2/parts': [], 'GET /api/v1/files/part-names': [], 'GET /api/v1/files/2/objects': OBJECTS,
                            'PUT /api/v1/files/2/parts': echo });
    render(<FilePartsCard file={KIT} />);
    fireEvent.change(await screen.findByLabelText('Part name'), { target: { value: 'Lid' } });
    const made = (name: string) => screen.getByRole<HTMLSelectElement>('combobox', { name });
    await screen.findByRole('option', { name: 'Object: lid_a' });
    fireEvent.change(made('Add a plate or object to Lid'), { target: { value: '3mf_object:8' } });
    fireEvent.change(made('Add a plate or object to Lid'), { target: { value: '3mf_object:9' } });
    expect(screen.queryByRole('button', { name: 'Remove Whole file' })).not.toBeInTheDocument();   // it is these objects now, not the file

    fireEvent.click(screen.getByRole('button', { name: 'Another part' }));
    fireEvent.change(screen.getByLabelText('Part 2 name'), { target: { value: 'Base' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save parts' }));
    expect(screen.getByRole('alert')).toHaveTextContent('Choose which plate or object “Base” is');
    expect(api.to('PUT', '/api/v1/files/2/parts')).toEqual([]);

    expect(within(made('Add a plate or object to Base')).getAllByRole('option').map(o => o.textContent))
      .toEqual(['Made of…', 'Whole file', 'Plate 1', 'Plate 2', 'Object: base']);                 // what Lid took is not offered again
    fireEvent.change(made('Add a plate or object to Base'), { target: { value: '3mf_object:10' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save parts' }));

    await waitFor(() => expect(screen.queryByRole('button', { name: 'Save parts' })).not.toBeInTheDocument());
    expect(api.to('PUT', '/api/v1/files/2/parts')[0]!.body).toEqual({ parts: [
      { name: 'Lid', target_kind: '3mf_object', target_ref: '8' }, { name: 'Lid', target_kind: '3mf_object', target_ref: '9' },
      { name: 'Base', target_kind: '3mf_object', target_ref: '10' }] });
  });

  it('never drops a part that lost its name; it asks for one or for the part to be removed', async () => {
    const api = stubFetch({ 'GET /api/v1/files/2/parts': [part('Lid', '3mf_object', '8', 'lid_a'), part('Base', '3mf_plate', '2', 'Plate 2')],
                            'GET /api/v1/files/part-names': [], 'GET /api/v1/files/2/objects': new Reply(503, { detail: 'No project builder' }),
                            'PUT /api/v1/files/2/parts': echo });
    render(<FilePartsCard file={KIT} />);
    expect(await screen.findByText(/Only plates can be picked: .*No project builder/)).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Part 1 name'), { target: { value: ' ' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save parts' }));
    expect(screen.getByRole('alert')).toHaveTextContent('Name the part made of lid_a, or remove it');
    fireEvent.click(screen.getByRole('button', { name: 'Remove part 1' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save parts' }));
    await waitFor(() => expect(api.to('PUT', '/api/v1/files/2/parts')[0]?.body)
      .toEqual({ parts: [{ name: 'Base', target_kind: '3mf_plate', target_ref: '2' }] }));
  });

  it('keeps what was typed when the save is refused', async () => {
    stubFetch({ 'GET /api/v1/files/1/parts': [], 'GET /api/v1/files/part-names': [], 'PUT /api/v1/files/1/parts': new Reply(422, { detail: 'Nope' }) });
    render(<FilePartsCard file={STL} />);
    fireEvent.change(await screen.findByLabelText('Part name'), { target: { value: 'Lid' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save part name' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(/^Nope$/);
    expect(screen.getByLabelText('Part name')).toHaveValue('Lid');
    expect(screen.getByRole('button', { name: 'Save part name' })).toBeEnabled();
  });

  it('says when the names could not be loaded, and retries', async () => {
    let tries = 0;
    stubFetch({ 'GET /api/v1/files/1/parts': () => (++tries === 1 ? new Reply(500, { detail: 'Down' }) : [part('Lid')]), 'GET /api/v1/files/part-names': [] });
    render(<FilePartsCard file={STL} />);
    expect(await screen.findByRole('alert')).toHaveTextContent('Down');
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(await screen.findByLabelText('Part name')).toHaveValue('Lid');
  });
});
