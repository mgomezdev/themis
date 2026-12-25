import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { PartDetailScreen } from './PartDetailScreen';
import { PartsScreen } from './PartsScreen';
import { Reply, stubFetch, type Call } from '../test/fetchStub';

const part = (id: number, name: string, extra: object = {}) => ({
  id, name, kind: 'printed', part_number: null, supplier: null, url: null, unit_cost: null, notes: null, default_file_id: null,
  files: [], components: [], used_in: [], created_at: '', updated_at: '', ...extra,
});
const whole = { target_kind: 'file', target_ref: null, target_label: null };
const linked = (file_id: number, filename: string, extra: object = {}) => ({
  file_id, filename, folder: '/', kind: 'stl', missing: false, is_default: false, thumbnail_url: null, targets: [whole], ...extra,
});
const file = (id: number, name: string, extra: object = {}) => ({
  id, original_filename: name, relative_path: name, folder: '/', size_bytes: 1, plate_count: 1, uploaded_at: '', missing: false, tags: [],
  thumbnail_url: null, plate_thumbnails: [], kind: 'stl', part_names: [], ...extra,
});

function open(path: string, routes: Record<string, unknown>) {
  const api = stubFetch(routes);
  render(<MemoryRouter initialEntries={[path]}><Routes>
    <Route path="/parts" element={<PartsScreen />} /><Route path="/parts/:id" element={<PartDetailScreen />} />
  </Routes></MemoryRouter>);
  return api;
}
afterEach(() => vi.unstubAllGlobals());

const PARTS = [part(1, 'Lid'), part(2, 'M3 screw', { kind: 'purchased', supplier: 'Bolt Co', unit_cost: 0.05 }),
               part(3, 'Lamp', { kind: 'assembly', components: [{ id: 1, name: 'Lid', kind: 'printed', quantity: 1 }] })];

describe('PartsScreen', () => {
  it('lists every part, a printed one without a file included, and narrows by kind and search', async () => {
    const user = userEvent.setup();
    open('/parts', { 'GET /api/v1/parts': PARTS });
    expect(await screen.findByRole('row', { name: /Lid.*No file yet/ })).toBeInTheDocument();
    const names = () => screen.queryAllByRole('link').map(a => a.textContent);
    expect(names()).toEqual(['Lid', 'M3 screw', 'Lamp']);
    await user.click(screen.getByRole('button', { name: 'Purchased' }));
    expect(names()).toEqual(['M3 screw']);
    await user.click(screen.getByRole('button', { name: 'All' }));
    await user.type(screen.getByLabelText('Search parts'), 'bolt');
    expect(names()).toEqual(['M3 screw']);
    await user.type(screen.getByLabelText('Search parts'), 'zzz');
    expect(screen.getByText('No matching parts')).toBeInTheDocument();
  });

  it('adds a part with just a name and a kind, and opens it', async () => {
    const user = userEvent.setup();
    const api = open('/parts?new=1', { 'GET /api/v1/parts': [], 'POST /api/v1/parts': part(9, 'Lamp', { kind: 'assembly' }),
                                       'GET /api/v1/parts/9': part(9, 'Lamp', { kind: 'assembly' }) });
    expect(await screen.findByText('No parts yet')).toBeInTheDocument();
    await user.type(screen.getByLabelText('Name'), 'Lamp');
    await user.selectOptions(screen.getByRole('combobox', { name: 'Kind' }), 'assembly');
    await user.click(screen.getByRole('button', { name: 'Add part' }));
    expect(await screen.findByRole('region', { name: 'Made of' })).toBeInTheDocument();
    expect(api.to('POST', '/api/v1/parts')[0]!.body).toEqual({ name: 'Lamp', kind: 'assembly' });
  });

  it('says so when the name is taken, and when the library can\'t be loaded', async () => {
    const user = userEvent.setup();
    vi.spyOn(console, 'error').mockImplementation(() => {});
    open('/parts?new=1', { 'GET /api/v1/parts': new Reply(500, { detail: 'disk full' }), 'POST /api/v1/parts': new Reply(409, { detail: 'There is already a part “Lid”' }) });
    expect(await screen.findByText(/Couldn't load the part library/)).toBeInTheDocument();
    expect(screen.queryByText('No parts yet')).not.toBeInTheDocument();
    await user.type(screen.getByLabelText('Name'), 'Lid');
    await user.click(screen.getByRole('button', { name: 'Add part' }));
    expect(await screen.findByText(/already a part “Lid”/)).toBeInTheDocument();
  });
});

describe('PartDetailScreen', () => {
  it('links a file to a part that has none', async () => {
    const user = userEvent.setup();
    const api = open('/parts/1', { 'GET /api/v1/parts/1': part(1, 'Lid'), 'GET /api/v1/files': [file(11, 'lid.stl'), file(12, 'base.stl'), file(13, 'notes.txt')],
                                   'PUT /api/v1/parts/1/files': part(1, 'Lid', { files: [linked(11, 'lid.stl')] }) });
    expect(await screen.findByText(/No file yet. That's fine/)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Link a file' }));
    await screen.findByTitle('Link lid.stl');
    expect(screen.queryByTitle('Link notes.txt')).not.toBeInTheDocument();
    await user.type(screen.getByLabelText('Search files'), 'LID');
    expect(screen.queryByTitle('Link base.stl')).not.toBeInTheDocument();
    await user.click(screen.getByTitle('Link lid.stl'));
    expect(await screen.findByRole('link', { name: 'lid.stl' })).toHaveAttribute('href', '/files?file=11');
    expect(api.to('PUT', '/api/v1/parts/1/files')[0]!.body).toEqual({ files: [{ file_id: 11, target_kind: 'file', target_ref: null }] });
    expect(screen.queryByRole('radiogroup')).not.toBeInTheDocument();                          // one file needs no default
  });

  it('asks what of a 3MF is the part, several objects together, beside the files already linked', async () => {
    const user = userEvent.setup();
    const api = open('/parts/1', {
      'GET /api/v1/parts/1': part(1, 'Lid', { files: [linked(11, 'lid.stl')] }), 'GET /api/v1/files': [file(20, 'kit.3mf', { kind: '3mf', plate_count: 2 })],
      'GET /api/v1/files/20/objects': [{ id: '8', name: 'lid_a', instances: 1 }, { id: '9', name: 'lid_b', instances: 1 }],
      'PUT /api/v1/parts/1/files': part(1, 'Lid', { files: [linked(11, 'lid.stl'), linked(20, 'kit.3mf')] }),
    });
    await user.click(await screen.findByRole('button', { name: 'Link a file' }));
    await user.click(await screen.findByTitle('Link kit.3mf'));
    await user.click(screen.getByLabelText('Whole file'));
    await user.click(await screen.findByLabelText('Object: lid_a'));                           // a piece replaces "the whole file"
    await user.click(screen.getByLabelText('Object: lid_b'));
    expect(screen.getByLabelText('Whole file')).not.toBeChecked();
    await user.click(screen.getByRole('button', { name: 'Link file' }));
    await waitFor(() => expect(api.to('PUT', '/api/v1/parts/1/files')[0]?.body).toEqual({ files: [
      { file_id: 11, target_kind: 'file', target_ref: null },
      { file_id: 20, target_kind: '3mf_object', target_ref: '8' }, { file_id: 20, target_kind: '3mf_object', target_ref: '9' }] }));
  });

  it('opens a linked 3MF with what it has, to add an object without losing the other files or the default', async () => {
    const user = userEvent.setup();
    const target = (ref: string, label: string) => ({ target_kind: '3mf_object', target_ref: ref, target_label: label });
    const kit = { ...linked(20, 'kit.3mf', { is_default: true }), targets: [target('8', 'lid_a')] };
    const api = open('/parts/1', {
      'GET /api/v1/parts/1': part(1, 'Lid', { default_file_id: 20, files: [linked(11, 'lid.stl'), kit] }),
      'GET /api/v1/files': [file(11, 'lid.stl'), file(20, 'kit.3mf', { kind: '3mf', plate_count: 1 })],
      'GET /api/v1/files/20/objects': [{ id: '8', name: 'lid_a', instances: 1 }, { id: '9', name: 'lid_b', instances: 1 }],
      'PUT /api/v1/parts/1/files': part(1, 'Lid', { default_file_id: 20, files: [linked(11, 'lid.stl'), kit] }),
    });
    await user.click(await screen.findByRole('button', { name: 'Link a file' }));
    await user.click(await screen.findByTitle('Link kit.3mf'));
    expect(screen.queryByTitle('Link lid.stl')).not.toBeInTheDocument();
    expect(await screen.findByLabelText('Object: lid_a')).toBeChecked();
    await user.click(screen.getByLabelText('Plate 1'));                                             // a plate holds its objects: one or the other
    expect(screen.getByLabelText('Object: lid_a')).not.toBeChecked();
    await user.click(screen.getByLabelText('Object: lid_a'));
    expect(screen.getByLabelText('Plate 1')).not.toBeChecked();
    await user.click(screen.getByLabelText('Object: lid_b'));
    await user.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(api.to('PUT', '/api/v1/parts/1/files')[0]?.body).toEqual({ files: [
      { file_id: 11, target_kind: 'file', target_ref: null },
      { file_id: 20, target_kind: '3mf_object', target_ref: '8' }, { file_id: 20, target_kind: '3mf_object', target_ref: '9' }] }));
  });

  it('sets, clears and shows the default of several files, and unlinks one', async () => {
    const user = userEvent.setup();
    const two = (def: number | null) => part(1, 'Lid', { default_file_id: def, files: [linked(11, 'v1.stl', { is_default: def === 11 }), linked(12, 'v2.stl', { is_default: def === 12, missing: true })] });
    const api = open('/parts/1', { 'GET /api/v1/parts/1': two(null), 'PUT /api/v1/parts/1/files': part(1, 'Lid', { files: [linked(11, 'v1.stl')] }),
                                   'PATCH /api/v1/parts/1': (c: Call) => two((c.body as { default_file_id: number | null }).default_file_id) });
    expect(await screen.findByText('Lost: not on the disk')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /No default/ })).not.toBeInTheDocument();
    await user.click(screen.getByLabelText('Use v2.stl by default'));
    await waitFor(() => expect(screen.getByLabelText('Use v2.stl by default')).toBeChecked());
    await user.click(screen.getByRole('button', { name: /No default/ }));
    await waitFor(() => expect(screen.getByLabelText('Use v2.stl by default')).not.toBeChecked());
    expect(api.to('PATCH', '/api/v1/parts/1').map(c => c.body)).toEqual([{ default_file_id: 12 }, { default_file_id: null }]);
    await user.click(screen.getByRole('button', { name: 'Unlink v2.stl' }));
    await waitFor(() => expect(screen.queryByText(/v2.stl/)).not.toBeInTheDocument());
    expect(api.to('PUT', '/api/v1/parts/1/files')[0]!.body).toEqual({ files: [{ file_id: 11, target_kind: 'file', target_ref: null }] });
  });

  it('builds an assembly: adds, changes how many, refuses a loop with the reason, and shows the totals', async () => {
    const user = userEvent.setup();
    const lamp = (q: number | null) => part(3, 'Lamp', { kind: 'assembly', components: q ? [{ id: 1, name: 'Lid', kind: 'printed', quantity: q }] : [] });
    const line = { part_id: 1, name: 'Lid', kind: 'printed', quantity: 12, unit_cost: null, file_id: null, files: [] };
    const api = open('/parts/3', {
      'GET /api/v1/parts/3': lamp(null), 'GET /api/v1/parts': [part(1, 'Lid'), part(3, 'Lamp', { kind: 'assembly' }), part(4, 'Room', { kind: 'assembly' })],
      'PUT /api/v1/parts/3/components': (c: Call) => {
        const sent = (c.body as { components: { part_id: number; quantity: number }[] }).components;
        return sent.some(x => x.part_id === 4) ? new Reply(409, { detail: '“Room” already contains “Lamp”' }) : lamp(sent[0]?.quantity ?? null);
      },
      'GET /api/v1/parts/3/contents': { part_id: 3, name: 'Lamp', kind: 'assembly', lines: [line, { ...line, part_id: 2, name: 'Screw', kind: 'purchased', quantity: 4, unit_cost: 0.25 }] },
    });
    await user.click(await screen.findByRole('button', { name: 'Add parts' }));
    expect(await screen.findByTitle('Add Lid')).toBeInTheDocument();
    expect(screen.queryByTitle('Add Lamp')).not.toBeInTheDocument();                           // not itself
    await user.click(screen.getByTitle('Add Lid'));
    const qty = await screen.findByLabelText('How many Lid');
    await user.clear(qty);
    await user.type(qty, '12{Enter}');
    await waitFor(() => expect(api.to('PUT', '/api/v1/parts/3/components')[1]?.body).toEqual({ components: [{ part_id: 1, quantity: 12 }] }));
    expect(api.to('PUT', '/api/v1/parts/3/components')).toHaveLength(2);                       // not one save per digit
    const totals = await screen.findByRole('region', { name: 'Everything in it' });
    await waitFor(() => expect(within(totals).getByText('12 ×')).toBeInTheDocument());
    expect(within(totals).getByText('No file yet')).toBeInTheDocument();
    expect(within(totals).getByText('Bought parts: $1.00')).toBeInTheDocument();
    await user.click(screen.getByTitle('Add Room'));
    expect(await screen.findByRole('alert')).toHaveTextContent(/^“Room” already contains “Lamp”$/);
    expect(screen.getByLabelText('How many Lid')).toHaveValue(12);
  });

  it('shows why a value is refused, in words', async () => {
    const user = userEvent.setup();
    open('/parts/2', { 'GET /api/v1/parts/2': part(2, 'M3 screw', { kind: 'purchased' }),
                       'PATCH /api/v1/parts/2': new Reply(422, { detail: [{ msg: 'Value error, A link starts with http:// or https://', loc: ['body', 'url'] }] }) });
    await user.type(await screen.findByLabelText('Link to buy it'), 'bolts');
    await user.click(screen.getByRole('button', { name: 'Save' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(/^A link starts with http/);
    expect(screen.getByLabelText('Link to buy it')).toHaveValue('bolts');
  });

  it('saves the details of a purchased part, blanks as none', async () => {
    const user = userEvent.setup();
    const screw = part(2, 'M3 screw', { kind: 'purchased', supplier: 'Bolt Co' });
    const api = open('/parts/2', { 'GET /api/v1/parts/2': screw, 'PATCH /api/v1/parts/2': { ...screw, supplier: null, unit_cost: 0.05 } });
    await user.clear(await screen.findByLabelText('Supplier'));
    await user.type(screen.getByLabelText('Cost each'), '0.05');
    await user.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Save' })).not.toBeInTheDocument());
    expect(api.to('PATCH', '/api/v1/parts/2')[0]!.body).toEqual({ name: 'M3 screw', kind: 'purchased', part_number: null, supplier: null, url: null, unit_cost: 0.05, notes: null });
    expect(screen.queryByRole('region', { name: 'Files' })).not.toBeInTheDocument();
  });

  it('deletes after asking, and says which assembly stops it', async () => {
    const user = userEvent.setup();
    let used = true;
    const api = open('/parts/1', { 'GET /api/v1/parts/1': part(1, 'Lid', { used_in: [{ id: 3, name: 'Lamp', kind: 'assembly' }] }), 'GET /api/v1/parts': [],
                                   'DELETE /api/v1/parts/1': () => (used ? new Reply(409, { detail: '“Lid” is used in Lamp' }) : { deleted: 1 }) });
    const remove = async () => {
      await user.click(await screen.findByRole('button', { name: 'Delete part' }));
      await user.click(screen.getByRole('button', { name: 'Delete' }));
    };
    await user.click(await screen.findByRole('button', { name: 'Delete part' }));
    expect(api.to('DELETE', '/api/v1/parts/1')).toHaveLength(0);
    await user.click(screen.getByRole('button', { name: 'Keep' }));
    await remove();
    expect(await screen.findByRole('alert')).toHaveTextContent('“Lid” is used in Lamp');
    used = false;
    await remove();
    expect(await screen.findByText('No parts yet')).toBeInTheDocument();
  });
});
