import { describe, it, expect, vi } from 'vitest';
import { render, screen, waitFor, fireEvent, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { PrintGroupsCard } from './PrintGroupsCard';
import { Reply, stubFetch } from '../test/fetchStub';
import type { ProjectGroup, ProjectItem } from '../api/projects';
import { asGroupId, asProjectId } from '../api/ids';

const group = (id: number, name: string, over: Partial<ProjectGroup> = {}): ProjectGroup => ({
  id: asGroupId(id), project_id: asProjectId(7), name, sort_order: id, is_default: id === 1, strategy: 'fixed', envelope_x: null, envelope_y: null,
  mix_colours: false, targets: [], max_parts: null, pool: null, pool_warning: null, pool_waiting: null, overrides: null, ...over,
});
const ITEM = { id: 50, project_id: 7, file_id: 1, file_name: 'Bracket.stl', quantity: 4, quantity_completed: 0, quantity_failed: 0,
  filament_manufacturer: null, filament_type: null, filament_subtype: null, filament_color: null, sort_order: 0, group_id: 1 } as ProjectItem;
const PRINTERS = [{ id: 3, name: 'Kepler', enabled: true, model_uuid: null, model_label: null, printer_type: 'bambu', bed_x_mm: 220, bed_y_mm: 230 }];

function open(groups: ProjectGroup[], printers = PRINTERS) {
  return stubFetch({
    'GET /api/v1/projects/7/groups': () => groups,
    'GET /api/v1/printers': printers,
    'GET /api/v1/printers/3/profiles': { print_profiles: ['0.12mm Fine', '0.20mm Standard'], filament_profiles: ['Galaxy PLA', 'Generic PLA'] },
    'GET /api/v1/printers/4/profiles': { print_profiles: [], filament_profiles: [] },
    'PATCH /api/v1/projects/7/groups/2': (c: { body: unknown }) => (groups[1] = { ...groups[1]!, ...(c.body as object) }),
    'PATCH /api/v1/projects/7/groups/1': (c: { body: unknown }) => ({ ...groups[0]!, ...(c.body as object) }),
    'PUT /api/v1/projects/7/groups/order': [],
    'POST /api/v1/projects/7/groups': group(3, 'Draft'),
    'PUT /api/v1/projects/7/items/50': { ...ITEM, group_id: 2 },
    'GET /api/v1/jobs/override-settings': [
      { key: 'enable_support', label: 'Enable supports', kind: 'bool', options: ['0', '1'] },
      { key: 'brim_type', label: 'Brim type', kind: 'enum', options: ['auto_brim', 'brim_ears', 'no_brim'] },
      { key: 'brim_width', label: 'Brim width', kind: 'text', options: [] },
    ],
  });
}

describe('PrintGroupsCard (BIZ-360)', () => {
  it('saves a typed override once, on blur, not on every keystroke', async () => {
    const { resetOverrideSettingsCache } = await import('./overrideSettings');
    resetOverrideSettingsCache();
    const api = open([group(1, 'Default Group'), group(2, 'Fine', { overrides: { brim_width: '5' } })]);
    render(<PrintGroupsCard projectId={asProjectId(7)} items={[]} />);
    const scope = await screen.findByTestId('group-overrides-2');
    const width = within(scope).getByLabelText('Brim width');
    fireEvent.change(width, { target: { value: '1' } });
    fireEvent.change(width, { target: { value: '10' } });
    expect(api.to('PATCH', '/api/v1/projects/7/groups/2')).toHaveLength(0);
    fireEvent.blur(width);
    await waitFor(() => expect(api.to('PATCH', '/api/v1/projects/7/groups/2').map(c => c.body)).toEqual([
      { overrides: { brim_width: '10' } }]));
    fireEvent.blur(width);                                                  // nothing changed since: no second save
    expect(api.to('PATCH', '/api/v1/projects/7/groups/2')).toHaveLength(1);
  });

  it("saves a group's setting overrides (enable supports, a brim type) and clears them when the last is removed", async () => {
    const { resetOverrideSettingsCache } = await import('./overrideSettings');
    resetOverrideSettingsCache();
    const api = open([group(1, 'Default Group'), group(2, 'Fine', { overrides: { brim_type: 'no_brim' } })]);
    render(<PrintGroupsCard projectId={asProjectId(7)} items={[]} />);
    const scope = await screen.findByTestId('group-overrides-2');
    expect((within(scope).getByLabelText<HTMLSelectElement>('Brim type')).value).toBe('no_brim');
    fireEvent.change(within(scope).getByLabelText('Add override'), { target: { value: 'enable_support' } });
    fireEvent.change(within(scope).getByLabelText('Brim type'), { target: { value: 'brim_ears' } });
    fireEvent.click(within(scope).getByRole('button', { name: 'Remove Enable supports' }));
    fireEvent.click(within(scope).getByRole('button', { name: 'Remove Brim type' }));
    await waitFor(() => expect(api.to('PATCH', '/api/v1/projects/7/groups/2').map(c => c.body)).toEqual([
      { overrides: { brim_type: 'no_brim', enable_support: '1' } },
      { overrides: { brim_type: 'brim_ears', enable_support: '1' } },
      { overrides: { brim_type: 'brim_ears' } },
      { overrides: null },
    ]));
  });

  it('adds a printer target to a group with Printer default, then sets its process profile', async () => {
    const api = open([group(1, 'Default Group'), group(2, 'Fine')]);
    render(<PrintGroupsCard projectId={asProjectId(7)} items={[ITEM]} />);
    await screen.findByDisplayValue('Fine');
    const fine = screen.getByTestId('group-2');
    await userEvent.click(fine.querySelector('button.pill.idle') as HTMLElement);         // its "+ Printer"
    await userEvent.click(await screen.findByRole('menuitem', { name: /^Kepler/ }));
    await waitFor(() => expect(api.to('PATCH', '/api/v1/projects/7/groups/2')).toHaveLength(1));
    expect(api.to('PATCH', '/api/v1/projects/7/groups/2')[0]!.body).toEqual({ targets: [{ target_key: '3', process_profile: '' }] });
  });

  it('saves a per-target process profile and keeps the other targets', async () => {
    const api = open([group(1, 'Default Group'),
      group(2, 'Fine', { targets: [{ target_key: '3', process_profile: '' }, { target_key: 'any', process_profile: 'X' }] })]);
    render(<PrintGroupsCard projectId={asProjectId(7)} items={[]} />);
    const sel = await screen.findByLabelText('Process profile for Kepler');
    await waitFor(() => expect([...(sel as HTMLSelectElement).options].map(o => o.textContent)).toContain('0.12mm Fine'));
    await userEvent.selectOptions(sel, '0.12mm Fine');
    await waitFor(() => expect(api.to('PATCH', '/api/v1/projects/7/groups/2')).toHaveLength(1));
    expect(api.to('PATCH', '/api/v1/projects/7/groups/2')[0]!.body).toEqual({
      targets: [{ target_key: '3', process_profile: '0.12mm Fine' }, { target_key: 'any', process_profile: 'X' }] });
  });

  it("sets a target's filament profile, and clears it back to the loaded slot's", async () => {
    const api = open([group(1, 'Default Group'),
      group(2, 'Fine', { targets: [{ target_key: '3', process_profile: '0.12mm Fine' }] })]);
    render(<PrintGroupsCard projectId={asProjectId(7)} items={[]} />);
    const sel = await screen.findByLabelText('Filament profile for Kepler');
    await waitFor(() => expect([...(sel as HTMLSelectElement).options].map(o => o.textContent)).toContain('Galaxy PLA'));
    await userEvent.selectOptions(sel, 'Galaxy PLA');
    await waitFor(() => expect(api.to('PATCH', '/api/v1/projects/7/groups/2')).toHaveLength(1));
    await waitFor(() => expect(sel).toHaveValue('Galaxy PLA'));
    await userEvent.selectOptions(sel, '');
    await waitFor(() => expect(api.to('PATCH', '/api/v1/projects/7/groups/2').map(c => c.body)).toEqual([
      { targets: [{ target_key: '3', process_profile: '0.12mm Fine', filament_profile: 'Galaxy PLA' }] },
      { targets: [{ target_key: '3', process_profile: '0.12mm Fine', filament_profile: null }] },
    ]));
  });

  it("keeps a target's filament profile when another printer is added", async () => {
    const api = open([group(1, 'Default Group'),
      group(2, 'Fine', { targets: [{ target_key: '4', process_profile: 'X', filament_profile: 'Galaxy PLA' }] })],
      [...PRINTERS, { ...PRINTERS[0]!, id: 4, name: 'Galileo' }]);
    render(<PrintGroupsCard projectId={asProjectId(7)} items={[]} />);
    await screen.findByDisplayValue('Fine');
    await userEvent.click(screen.getByTestId('group-2').querySelector('button.pill.idle') as HTMLElement);
    await userEvent.click(await screen.findByRole('menuitem', { name: /^Kepler/ }));
    await waitFor(() => expect(api.to('PATCH', '/api/v1/projects/7/groups/2')).toHaveLength(1));
    expect(api.to('PATCH', '/api/v1/projects/7/groups/2')[0]!.body).toEqual({ targets: [
      { target_key: '4', process_profile: 'X', filament_profile: 'Galaxy PLA' }, { target_key: '3', process_profile: '' }] });
  });

  it('sets a custom envelope, reorders, adds a group and moves an item', async () => {
    const api = open([group(1, 'Default Group'), group(2, 'Fine')]);
    render(<PrintGroupsCard projectId={asProjectId(7)} items={[ITEM]} />);
    await screen.findByDisplayValue('Fine');
    const fine = screen.getByTestId('group-2');
    fireEvent.click(fine.querySelector('input[type="checkbox"]') as HTMLElement);          // untick "smallest selected bed"
    await waitFor(() => expect(api.to('PATCH', '/api/v1/projects/7/groups/2')[0]?.body).toEqual({ envelope_x: 256, envelope_y: 256 }));   // no targets: the 256 default

    await userEvent.click(screen.getByRole('button', { name: 'Move Fine up' }));
    await waitFor(() => expect(api.to('PUT', '/api/v1/projects/7/groups/order')[0]?.body).toEqual({ group_ids: [2, 1] }));
    expect((screen.getByRole<HTMLButtonElement>('button', { name: 'Move Default Group up' })).disabled).toBe(true);

    await userEvent.type(screen.getByPlaceholderText('New group name'), 'Draft');
    await userEvent.click(screen.getByRole('button', { name: '+ New group' }));
    await waitFor(() => expect(api.to('POST', '/api/v1/projects/7/groups')[0]?.body).toEqual({ name: 'Draft' }));

    await userEvent.selectOptions(screen.getByLabelText('Group for Bracket.stl'), '2');
    await waitFor(() => expect(api.to('PUT', '/api/v1/projects/7/items/50')[0]?.body).toEqual({ group_id: 2 }));
  });

  it('never offers to delete the Default Group', async () => {
    open([group(1, 'Default Group'), group(2, 'Fine')]);
    render(<PrintGroupsCard projectId={asProjectId(7)} items={[]} />);
    await screen.findByDisplayValue('Fine');
    expect(screen.getByTestId('group-1').textContent).not.toContain('Delete');
    expect(screen.getByTestId('group-2').textContent).toContain('Delete');
  });

  it('starts a custom envelope from the auto bed of its printers, and shows ungrouped items in the Default Group', async () => {
    const api = open([group(1, 'Default Group', { targets: [{ target_key: '3', process_profile: '' }] }), group(2, 'Fine')]);
    render(<PrintGroupsCard projectId={asProjectId(7)} items={[{ ...ITEM, group_id: null }]} />);
    const def = await screen.findByTestId('group-1');
    await waitFor(() => expect(def.textContent).toContain('Bracket.stl'));
    await waitFor(() => expect(def.textContent).toContain('220 × 230 mm'));
    fireEvent.click(def.querySelector('input[type="checkbox"]') as HTMLElement);
    await waitFor(() => expect(api.to('PATCH', '/api/v1/projects/7/groups/1')[0]?.body).toEqual({ envelope_x: 220, envelope_y: 230 }));
  });

  it('re-reads the groups after a refused change', async () => {
    let reads = 0;
    const api = stubFetch({
      'GET /api/v1/projects/7/groups': () => { reads += 1; return [group(1, 'Default Group')]; },
      'GET /api/v1/printers': PRINTERS,
      'PATCH /api/v1/projects/7/groups/1': new Reply(422, 'name too long'),
    });
    render(<PrintGroupsCard projectId={asProjectId(7)} items={[]} />);
    const name = await screen.findByLabelText('Group name');
    const user = userEvent.setup();
    await user.clear(name);
    await user.type(name, 'Renamed');
    await user.tab();
    await waitFor(() => expect(api.to('PATCH', '/api/v1/projects/7/groups/1').map(c => c.body)).toEqual([{ name: 'Renamed' }]));
    expect(await screen.findByText(/422/)).toBeTruthy();
    await waitFor(() => expect(reads).toBe(2));
  });
});

describe('PrintGroupsCard pools (BIZ-362)', () => {
  it('switches a group to pack when a printer picks it up, then caps the parts per plate', async () => {
    const api = open([group(1, 'Default Group'), group(2, 'Pool')]);
    const { rerender } = render(<PrintGroupsCard projectId={asProjectId(7)} items={[]} />);
    const sel = await screen.findByLabelText('Packing for Pool');
    expect(screen.getAllByText(/the smallest selected bed/)).toHaveLength(2);
    fireEvent.change(sel, { target: { value: 'pool' } });
    await waitFor(() => expect(api.to('PATCH', '/api/v1/projects/7/groups/2')[0]?.body).toEqual({ strategy: 'pool' }));
    rerender(<PrintGroupsCard projectId={asProjectId(7)} items={[]} />);
  });

  it('shows the pool counts and warning, has no envelope, and saves a whole-number cap (blank = any)', async () => {
    const api = open([group(1, 'Default Group'), group(2, 'Pool', {
      strategy: 'pool', max_parts: 4, pool: { done: 3, printing: 2, left: 5 }, pool_waiting: 4, pool_warning: 'Pool: no eligible printer can take the remaining parts' })]);
    render(<PrintGroupsCard projectId={asProjectId(7)} items={[]} />);
    expect((await screen.findByTestId('pool-2')).textContent).toBe('3 done · 2 printing · 4 waiting · 5 not on a plate');
    expect(screen.getByRole('alert').textContent).toContain('no eligible printer');
    expect(screen.getAllByText(/the smallest selected bed/)).toHaveLength(1);        // only the fixed Default group
    const cap = screen.getByLabelText('Most parts per plate');
    expect((cap as HTMLInputElement).value).toBe('4');
    fireEvent.change(cap, { target: { value: '6.7' } });
    fireEvent.blur(cap);
    await waitFor(() => expect(api.to('PATCH', '/api/v1/projects/7/groups/2')[0]?.body).toEqual({ max_parts: 6 }));
    fireEvent.change(cap, { target: { value: '' } });
    fireEvent.blur(cap);
    await waitFor(() => expect(api.to('PATCH', '/api/v1/projects/7/groups/2')[1]?.body).toEqual({ max_parts: null }));
    fireEvent.change(cap, { target: { value: '0' } });
    fireEvent.blur(cap);
    expect(api.to('PATCH', '/api/v1/projects/7/groups/2')).toHaveLength(2);         // 0 is refused, not saved
  });

  it('replaces unsaved edits with the saved values when the server changes them', async () => {
    const { resetOverrideSettingsCache } = await import('./overrideSettings');
    resetOverrideSettingsCache();
    const groups = [group(1, 'Default Group'), group(2, 'Pool', { strategy: 'pool', max_parts: 4 }),
                    group(3, 'Big', { envelope_x: 200, envelope_y: 180, overrides: { brim_width: '5' } })];
    open(groups);
    const { rerender } = render(<PrintGroupsCard projectId={asProjectId(7)} items={[]} refreshKey={0} />);
    const cap = await screen.findByLabelText<HTMLInputElement>('Most parts per plate');
    const big = within(screen.getByTestId('group-3'));
    fireEvent.change(cap, { target: { value: '9' } });
    fireEvent.change(screen.getByDisplayValue('Pool'), { target: { value: 'Typed' } });
    fireEvent.change(big.getByLabelText('Envelope X (mm)'), { target: { value: '99' } });
    const width = within(await screen.findByTestId('group-overrides-3')).getByLabelText<HTMLInputElement>('Brim width');
    fireEvent.change(width, { target: { value: '1' } });
    groups[1] = { ...groups[1]!, name: 'Pool B', max_parts: 8 };
    groups[2] = { ...groups[2]!, envelope_x: 210, overrides: { brim_width: '7' } };
    rerender(<PrintGroupsCard projectId={asProjectId(7)} items={[]} refreshKey={1} />);
    await waitFor(() => expect(cap.value).toBe('8'));
    expect(screen.getByDisplayValue('Pool B')).toBeTruthy();
    expect((big.getByLabelText<HTMLInputElement>('Envelope X (mm)')).value).toBe('210');
    expect(width.value).toBe('7');
  });

  it("doesn't carry one group's unsaved edits to the next when the Builder switches groups", async () => {
    open([group(1, 'Default Group'), group(2, 'A', { envelope_x: 200, envelope_y: 180 }),
          group(3, 'B', { envelope_x: 200, envelope_y: 180 })]);
    const { rerender } = render(<PrintGroupsCard projectId={asProjectId(7)} items={[]} groupId={2} />);
    await screen.findByDisplayValue('A');
    fireEvent.change(screen.getByLabelText('Envelope X (mm)'), { target: { value: '99' } });
    rerender(<PrintGroupsCard projectId={asProjectId(7)} items={[]} groupId={3} />);
    await screen.findByDisplayValue('B');
    expect((screen.getByLabelText<HTMLInputElement>('Envelope X (mm)')).value).toBe('200');
  });

  // BIZ-408: CI once lost this edit. When the render that mounts a row overruns React's 5 ms slice (coverage, a loaded runner),
  // React commits the row but runs its effects in a later task; an edit made in between was overwritten by the row's
  // "copy the saved value into the input" effect, so the blur saw the old cap and saved nothing. Forced here: every scheduler
  // tick reads as 10 ms, and the edit lands in the microtask right after the commit, before the effects' task.
  it('keeps a cap typed before the new row has run its effects (BIZ-408)', async () => {
    const api = open([group(1, 'Default Group'), group(2, 'Pool', { strategy: 'pool', max_parts: 4 })]);
    const env = globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean };
    const wasAct = env.IS_REACT_ACT_ENVIRONMENT;
    let t = 0;
    const now = vi.spyOn(performance, 'now').mockImplementation(() => (t += 10));
    const container = document.body.appendChild(document.createElement('div'));
    const mounted = new Promise<HTMLInputElement>(resolve => {
      const mo = new MutationObserver(() => {
        const el = container.querySelector<HTMLInputElement>('[aria-label="Most parts per plate"]');
        if (el) { mo.disconnect(); resolve(el); }
      });
      mo.observe(container, { childList: true, subtree: true });
    });
    env.IS_REACT_ACT_ENVIRONMENT = false;                     // let the groups load commit through React's scheduler, not act()
    try {
      render(<PrintGroupsCard projectId={asProjectId(7)} items={[]} />, { container });
      const cap = await mounted;
      fireEvent.change(cap, { target: { value: '6' } });
      expect(cap.value).toBe('6');
      fireEvent.blur(cap);
    } finally {
      env.IS_REACT_ACT_ENVIRONMENT = wasAct;
      now.mockRestore();
    }
    await waitFor(() => expect(api.to('PATCH', '/api/v1/projects/7/groups/2').map(c => c.body)).toEqual([{ max_parts: 6 }]));
  });
});
