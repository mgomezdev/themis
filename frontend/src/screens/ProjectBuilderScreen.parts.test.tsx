// The Builder's part picker: what choosing a part or an assembly brings in, and when it asks which file to use.
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ProjectBuilderScreen } from './ProjectBuilderScreen';
import { Reply, stubFetch } from '../test/fetchStub';

const libraryPart = (id: number, name: string, kind = 'printed') => ({
  id, name, kind, part_number: null, supplier: null, url: null, unit_cost: null, notes: null, default_file_id: null,
  files: [], components: [], used_in: [], created_at: '', updated_at: '',
});
const choice = (file_id: number, filename: string, is_default = false) => ({
  file_id, filename, folder: '/', kind: 'stl', is_default, usable: true, items: [{ kind: 'stl', source_ref: null, label: null }],
});
const line = (part_id: number, name: string, extra: object = {}) => ({ part_id, name, kind: 'printed', quantity: 1, unit_cost: null, file_id: null, files: [], ...extra });

const LID = line(1, 'Lid', { files: [choice(11, 'lid_v1.stl'), choice(12, 'lid_v2.stl')] });
const LID_DEFAULT = line(1, 'Lid', { file_id: 12, files: [choice(11, 'lid_v1.stl'), choice(12, 'lid_v2.stl', true)] });
const contents = (part_id: number, name: string, kind: string, lines: object[]) => ({ part_id, name, kind, lines });
const PROJECT = {
  id: 7, name: 'Lamp', customer: '', order_type: 'internal', on_hold: false, due_date: null, notes: null, amount_paid: null, payment_status: 'unpaid',
  stage: 'planning', customer_id: null, customer_name: null, price: null, links: [], items: [],
  parts: [{ id: 80, project_id: 7, name: 'Shade', quantity: 2, allocated: false, unit_cost: null, sort_order: 0, created_at: '', library_part_id: 3, needs_file: true }],
};

function open(over: Record<string, unknown> = {}) {
  const api = stubFetch({
    'GET /api/v1/files': [], 'GET /api/v1/plugins': { plugins: [], selections: {} }, 'GET /api/v1/printers': [], 'GET /api/v1/customers': [],
    'GET /api/v1/projects/7': PROJECT, 'GET /api/v1/projects/7/groups': [],
    'GET /api/v1/parts': [libraryPart(1, 'Lid'), libraryPart(2, 'Desk lamp', 'assembly'), libraryPart(3, 'Shade')],
    ...over,
  });
  render(<MemoryRouter initialEntries={['/projects/7/edit']}><Routes><Route path="/projects/:id/edit" element={<ProjectBuilderScreen />} /></Routes></MemoryRouter>);
  return api;
}
async function openParts(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole('button', { name: 'Parts' }));
  await screen.findByTitle('Add Lid');
}
async function openAssemblies(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole('button', { name: 'Assemblies' }));
}

afterEach(() => vi.unstubAllGlobals());

describe('Project Builder: parts of the part library', () => {
  it('lists assemblies under their own switch, apart from single parts, with their own search', async () => {
    const user = userEvent.setup();
    open();
    await openParts(user);
    expect(screen.getByTitle('Add Shade')).toBeInTheDocument();
    expect(screen.queryByTitle('Add Desk lamp')).not.toBeInTheDocument();
    await user.type(screen.getByLabelText('Search parts'), 'lid');
    await openAssemblies(user);
    expect(await screen.findByTitle('Add Desk lamp')).toBeInTheDocument();                    // the parts search doesn't carry over
    expect(screen.queryByTitle('Add Lid')).not.toBeInTheDocument();
    await user.type(screen.getByLabelText('Search assemblies'), 'zzz');
    expect(screen.getByText('No matching assemblies')).toBeInTheDocument();
  });

  it('says how to make an assembly when the library only has single parts', async () => {
    const user = userEvent.setup();
    open({ 'GET /api/v1/parts': [libraryPart(1, 'Lid')] });
    await openAssemblies(user);
    expect(await screen.findByText(/^No assemblies yet\. Add one under Parts/)).toBeInTheDocument();
  });

  it('asks which file to print a part from when it has several and no default', async () => {
    const user = userEvent.setup();
    open({ 'GET /api/v1/parts/1/contents': contents(1, 'Lid', 'printed', [LID]) });
    await openParts(user);
    await user.click(screen.getByTitle('Add Lid'));
    const panel = await screen.findByRole('group', { name: 'Files for Lid' });
    expect(within(panel).getByRole('button', { name: 'Add to project' })).toBeDisabled();
    expect(screen.queryByLabelText('Quantity of lid_v1.stl')).not.toBeInTheDocument();
    await user.click(within(panel).getByRole('radio', { name: /lid_v1/ }));
    await user.click(within(panel).getByRole('button', { name: 'Add to project' }));
    expect(screen.getByLabelText('Quantity of lid_v1.stl')).toHaveValue(1);
    expect(screen.getByText('Added Lid: 1 to print.')).toBeInTheDocument();
    expect(screen.getByTitle('Add Lid')).toBeInTheDocument();                                 // back at the parts
  });

  it('uses the default without asking, unless asked to choose', async () => {
    const user = userEvent.setup();
    open({ 'GET /api/v1/parts/1/contents': contents(1, 'Lid', 'printed', [LID_DEFAULT]) });
    await openParts(user);
    await user.click(screen.getByTitle('Add Lid'));
    expect(await screen.findByLabelText('Quantity of lid_v2.stl')).toHaveValue(1);
    await user.click(screen.getByLabelText(/Let me choose files/));
    await user.click(screen.getByTitle('Add Lid'));
    expect(await screen.findByRole('radio', { name: /lid_v2/ })).toBeChecked();
    await user.click(screen.getByRole('radio', { name: /lid_v1/ }));
    await user.click(screen.getByRole('button', { name: 'Add to project' }));
    expect(screen.getByLabelText('Quantity of lid_v1.stl')).toHaveValue(1);
  });

  it('brings in everything of an assembly, times the quantity, and saves which library part each row is', async () => {
    const user = userEvent.setup();
    const api = open({
      'GET /api/v1/parts/2/contents': contents(2, 'Desk lamp', 'assembly', [
        { ...LID_DEFAULT, quantity: 2 }, line(3, 'Shade'), line(4, 'M3 screw', { kind: 'purchased', quantity: 6, unit_cost: 0.05 })]),
      'PATCH /api/v1/projects/7': PROJECT, 'POST /api/v1/projects/7/items': { id: 60 }, 'POST /api/v1/projects/7/parts': { id: 90 }, 'PUT /api/v1/projects/7/parts/80': {},
    });
    await openAssemblies(user);
    await screen.findByTitle('Add Desk lamp');
    await user.clear(screen.getByLabelText('How many to add'));
    await user.type(screen.getByLabelText('How many to add'), '3');
    await user.click(screen.getByTitle('Add Desk lamp'));
    expect(await screen.findByLabelText('Quantity of lid_v2.stl')).toHaveValue(6);
    expect(screen.getByText(/^Added Desk lamp: 6 to print, 18 to buy\. No file yet for Shade/)).toBeInTheDocument();
    expect(screen.getByText(/not printed: 2 parts, under Details/)).toBeInTheDocument();                 // also seen where one adds them
    await user.click(screen.getByRole('button', { name: /^Save (draft|changes)$/ }));
    await waitFor(() => expect(api.to('POST', '/api/v1/projects/7/parts')).toHaveLength(1));
    expect(api.to('POST', '/api/v1/projects/7/items').map(c => c.body)).toMatchObject([{ file_id: 12, quantity: 6, library_part_id: 1 }]);
    expect(api.to('POST', '/api/v1/projects/7/parts')[0]!.body).toMatchObject({ name: 'M3 screw', quantity: 18, unit_cost: 0.05, library_part_id: 4 });
    expect(api.to('PUT', '/api/v1/projects/7/parts/80')[0]!.body).toMatchObject({ name: 'Shade', quantity: 5 });       // 2 were there already
  });

  it('turns a part that waited for a file into an item once there is one, and says so while there is none', async () => {
    const user = userEvent.setup();
    let files: object[] = [];
    open({ 'GET /api/v1/parts/3/contents': () => contents(3, 'Shade', 'printed', [line(3, 'Shade', { files, file_id: files.length ? 31 : null })]) });
    await user.click(await screen.findByRole('tab', { name: /Details/ }));
    await user.click(await screen.findByRole('button', { name: 'Print Shade' }));
    expect(await screen.findByText(/Shade still has no file/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Print Shade' })).toBeInTheDocument();
    files = [choice(31, 'shade.stl')];
    await user.click(screen.getByRole('button', { name: 'Print Shade' }));
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Print Shade' })).not.toBeInTheDocument());
    await user.click(screen.getByRole('tab', { name: /Items/ }));
    expect(screen.getByLabelText('Quantity of shade.stl')).toHaveValue(2);
  });

  it('says why a part could not be added and changes nothing', async () => {
    const user = userEvent.setup();
    open({ 'GET /api/v1/parts/1/contents': new Reply(404, { detail: 'Part 1 not found' }) });
    await openParts(user);
    await user.click(screen.getByTitle('Add Lid'));
    expect(await screen.findByText('Could not add the part: Part 1 not found')).toBeInTheDocument();
    expect(screen.queryByLabelText(/^Quantity of/)).not.toBeInTheDocument();
  });
});
