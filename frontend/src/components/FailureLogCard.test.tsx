import { describe, it, expect, vi } from 'vitest';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { FailureLogCard } from './FailureLogCard';
import { Reply, stubFetch } from '../test/fetchStub';
import type { ProjectItem } from '../api/projects';
import { asProjectId } from '../api/ids';

const ITEM = { id: 50, project_id: 7, file_id: 1, file_name: 'Bracket.stl', quantity: 4, quantity_completed: 2, quantity_failed: 1,
  filament_manufacturer: null, filament_type: null, filament_subtype: null, filament_color: null, sort_order: 0, group_id: 1,
  quantity_held: 1 } as ProjectItem;
const LOG = [
  { id: 1, project_item_id: 50, file_name: 'Bracket.stl', job_id: 5, printer_id: 3, printer_name: 'Kepler', quantity_failed: 1,
    created_at: '2026-11-03T10:00:00+00:00', resolution: 'requeued', snapshot: true },
  { id: 2, project_item_id: 50, file_name: 'Bracket.stl', job_id: 9, printer_id: 4, printer_name: 'Juno', quantity_failed: 1,
    created_at: '2026-11-03T12:00:00+00:00', resolution: 'held', snapshot: false },
];

describe('FailureLogCard (BIZ-364)', () => {
  it('lists each failure with its printer and status, and offers Reprint / Drop for held parts', async () => {
    const onChanged = vi.fn();
    const api = stubFetch({
      'GET /api/v1/projects/7/failures': LOG,
      'POST /api/v1/projects/7/items/50/held': { requeued_job_ids: [12] },
    });
    render(<FailureLogCard projectId={asProjectId(7)} items={[ITEM]} onChanged={onChanged} />, { wrapper: MemoryRouter });
    expect(await screen.findByText('Kepler')).toBeTruthy();
    expect(screen.getByText('Juno')).toBeTruthy();
    expect(screen.getByText('Back in the queue')).toBeTruthy();
    expect(screen.getAllByText('Held').length).toBeGreaterThan(0);
    // BIZ-404: only the failure whose closeout saved a plate snapshot links to it.
    expect(screen.getAllByRole('link', { name: 'Plate' }).map(a => a.getAttribute('href'))).toEqual(['/api/v1/jobs/5/closeout/snapshot']);

    fireEvent.click(screen.getByRole('button', { name: 'Reprint' }));
    await waitFor(() => expect(api.to('POST', '/api/v1/projects/7/items/50/held')[0]?.body).toEqual({ action: 'reprint' }));
    await waitFor(() => expect(onChanged).toHaveBeenCalled());
  });

  it('shows nothing for a project with no failures or held parts', async () => {
    stubFetch({ 'GET /api/v1/projects/7/failures': [] });
    const { container } = render(<FailureLogCard projectId={asProjectId(7)} items={[{ ...ITEM, quantity_held: 0 }]} />, { wrapper: MemoryRouter });
    await waitFor(() => expect(container.textContent).toBe(''));
  });

  describe('new project from held parts (BIZ-353)', () => {
    const OTHER = { ...ITEM, id: 51, file_name: 'Hinge.stl', quantity_held: 2 } as ProjectItem;
    const routes = (extra: Record<string, unknown> = {}) => ({
      'GET /api/v1/projects/7/failures': LOG,
      'POST /api/v1/projects/from-held': { id: 42, name: 'Results — held parts' },
      ...extra,
    });
    const renderAt = (onChanged = vi.fn()) => render(
      <MemoryRouter initialEntries={['/projects/7']}>
        <Routes>
          <Route path="/projects/7" element={<FailureLogCard projectId={asProjectId(7)} items={[ITEM, OTHER]} onChanged={onChanged} />} />
          <Route path="/projects/42" element={<div>new project page</div>} />
        </Routes>
      </MemoryRouter>);

    it('creates a project from the picked held items and opens it', async () => {
      const api = stubFetch(routes());
      const onChanged = vi.fn();
      renderAt(onChanged);
      fireEvent.click(await screen.findByRole('checkbox', { name: /^Include Hinge\.stl \(item #\d+\) in a new project$/ }));   // leave it out
      fireEvent.click(screen.getByRole('button', { name: 'New project from held parts' }));

      expect(await screen.findByText('new project page')).toBeTruthy();
      expect(api.to('POST', '/api/v1/projects/from-held')[0]?.body).toEqual({ items: [{ project_id: 7, item_id: 50 }], name: null });
      expect(onChanged).toHaveBeenCalled();
    });

    it('cannot create one with nothing picked, and shows a refusal', async () => {
      stubFetch(routes({ 'POST /api/v1/projects/from-held': new Reply(409, { detail: 'Nothing of item 50 is held' }) }));
      renderAt();
      const create = await screen.findByRole<HTMLButtonElement>('button', { name: 'New project from held parts' });
      fireEvent.click(screen.getByRole('checkbox', { name: /^Include Hinge\.stl \(item #\d+\) in a new project$/ }));
      fireEvent.click(screen.getByRole('checkbox', { name: /^Include Bracket\.stl \(item #\d+\) in a new project$/ }));
      expect(create.disabled).toBe(true);
      fireEvent.click(screen.getByRole('checkbox', { name: /^Include Bracket\.stl \(item #\d+\) in a new project$/ }));
      fireEvent.click(create);
      expect(await screen.findByText(/Nothing of item 50 is held/)).toBeTruthy();
    });

    it('disables Reprint and Drop while the new project is being created', async () => {
      let release: (v: unknown) => void = () => {};
      stubFetch(routes({ 'POST /api/v1/projects/from-held': () => new Promise(r => { release = r; }) }));
      renderAt();
      fireEvent.click(await screen.findByRole('button', { name: 'New project from held parts' }));
      await waitFor(() => expect(screen.getAllByRole('button', { name: 'Reprint' }).every(b => (b as HTMLButtonElement).disabled)).toBe(true));
      expect(screen.getAllByRole('button', { name: 'Drop' }).every(b => (b as HTMLButtonElement).disabled)).toBe(true);
      release({ id: 42, name: 'x' });
      expect(await screen.findByText('new project page')).toBeTruthy();
    });

    it('links a moved failure to the project that took the parts', async () => {
      stubFetch({ 'GET /api/v1/projects/7/failures': [{ ...LOG[1], resolution: 'moved', moved_to_project_id: 42 }] });
      render(<FailureLogCard projectId={asProjectId(7)} items={[{ ...ITEM, quantity_held: 0 }]} />, { wrapper: MemoryRouter });
      expect(await screen.findByText('Moved')).toBeTruthy();
      expect(screen.getByRole('link', { name: 'Project #42' }).getAttribute('href')).toBe('/projects/42');
    });
  });
});
