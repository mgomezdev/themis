import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { asFileId } from '../api/ids';
import { Reply, stubFetch, type Call } from '../test/fetchStub';
import { FilePartsCard } from './FilePartsCard';

const STL = { id: asFileId(1), kind: 'stl' as const, plate_count: 1 };
const KIT = { id: asFileId(2), kind: '3mf' as const, plate_count: 2 };
const part = (name: string, target_kind = 'file', target_ref: string | null = null, target_label: string | null = null) =>
  ({ name, target_kind, target_ref, target_label });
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

  it('clearing the name takes it off the file', async () => {
    const api = stubFetch({ 'GET /api/v1/files/1/parts': [part('Lid')], 'GET /api/v1/files/part-names': ['Lid'], 'PUT /api/v1/files/1/parts': echo });
    render(<FilePartsCard file={STL} />);
    fireEvent.change(await screen.findByLabelText('Part name'), { target: { value: '' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save part name' }));
    await waitFor(() => expect(api.to('PUT', '/api/v1/files/1/parts')[0]?.body).toEqual({ parts: [] }));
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
