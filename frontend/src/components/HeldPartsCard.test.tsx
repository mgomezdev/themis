import { describe, it, expect } from 'vitest';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { HeldPartsCard } from './HeldPartsCard';
import { Reply, stubFetch } from '../test/fetchStub';

const A = { project_id: 3, project_name: 'ACME brackets', customer: 'ACME', item_id: 30, file_id: 1, file_name: 'Bracket.stl',
            quantity_held: 2, group_name: 'Default Group' };
const B = { project_id: 4, project_name: 'Lids', customer: null, item_id: 40, file_id: 2, file_name: 'Lid.stl', quantity_held: 1,
            group_name: 'Default Group' };

function open(routes: Record<string, unknown>) {
  const api = stubFetch({ 'GET /api/v1/projects/held-parts': [A, B], ...routes });
  render(
    <MemoryRouter initialEntries={['/projects']}>
      <Routes>
        <Route path="/projects" element={<HeldPartsCard />} />
        <Route path="/projects/:id/edit" element={<div>Builder</div>} />
      </Routes>
    </MemoryRouter>,
  );
  return api;
}

describe('HeldPartsCard', () => {
  it('lists held parts from every project, with the customer only where there is one', async () => {
    open({});
    expect(await screen.findByTestId('held-3-30')).toBeTruthy();
    expect(screen.getByText('Bracket.stl × 2')).toBeTruthy();
    expect(screen.getByRole('link', { name: 'Lids' }).getAttribute('href')).toBe('/projects/4');
    expect(screen.getByTestId('held-3-30').textContent).toContain('ACME');
    expect(screen.getByTestId('held-4-40').querySelector('.pill')).toBeNull();
    expect(screen.getByRole<HTMLButtonElement>('button', { name: 'New project from picked parts' }).disabled).toBe(true);
  });

  it('renders nothing when no part is held', async () => {
    const api = open({ 'GET /api/v1/projects/held-parts': [] });
    await waitFor(() => expect(api.to('GET', '/api/v1/projects/held-parts').length).toBe(1));
    expect(screen.queryByTestId('held-parts')).toBeNull();
  });

  it('turns parts picked across projects into one new project and opens it in the Builder', async () => {
    const api = open({ 'POST /api/v1/projects/from-held': { id: 12, name: 'x' } });
    await screen.findByTestId('held-3-30');
    fireEvent.click(screen.getByRole('checkbox', { name: 'Pick Bracket.stl × 2 from ACME brackets' }));
    fireEvent.click(screen.getByRole('checkbox', { name: 'Pick Lid.stl × 1 from Lids' }));
    expect(screen.getByPlaceholderText('Held parts from 2 projects')).toBeTruthy();
    fireEvent.change(screen.getByRole('textbox', { name: 'Name of the new project' }), { target: { value: ' Fix batch ' } });
    fireEvent.click(screen.getByRole('button', { name: 'New project from 3 parts' }));

    await waitFor(() => expect(api.to('POST', '/api/v1/projects/from-held')[0]?.body).toEqual({
      items: [{ project_id: 3, item_id: 30 }, { project_id: 4, item_id: 40 }], name: 'Fix batch' }));
    expect(await screen.findByText('Builder')).toBeTruthy();
  });

  it('shows a refusal as an alert, stays put and reloads what is still held', async () => {
    let calls = 0;
    open({ 'GET /api/v1/projects/held-parts': () => (++calls === 1 ? [A, B] : [B]),
           'POST /api/v1/projects/from-held': new Reply(409, { detail: 'Item 30 has nothing held' }) });
    await screen.findByTestId('held-3-30');
    fireEvent.click(screen.getByRole('checkbox', { name: 'Pick Bracket.stl × 2 from ACME brackets' }));
    fireEvent.click(screen.getByRole('button', { name: 'New project from 2 parts' }));
    expect((await screen.findByRole('alert')).textContent).toMatch(/nothing held/);
    expect(screen.queryByText('Builder')).toBeNull();
    await waitFor(() => expect(screen.queryByTestId('held-3-30')).toBeNull());     // the stale row is gone
    expect(screen.getByRole<HTMLButtonElement>('button', { name: 'New project from picked parts' }).disabled).toBe(true);
  });
});
