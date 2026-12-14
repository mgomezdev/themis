import { describe, it, expect, vi } from 'vitest';
import { act, render, screen, waitFor, fireEvent, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { ReprintDialog } from './ReprintDialog';
import { Reply, stubFetch } from '../test/fetchStub';
import { asProjectId } from '../api/ids';

const PRINTED = {
  item_id: 50, file_id: 1, file_name: 'Bracket.stl', quantity: 4, group_id: 1, group_name: 'Default Group',
  filament: { manufacturer: 'Polymaker', type: 'PLA', subtype: 'silk', color: '#c0c0c0' }, source: 'snapshot', job_id: 9,
  printer_name: 'Kepler', model_uuid: 'm1', model_label: 'Elegoo Centauri Carbon', process_profile: '0.20mm Standard',
  settings_as_printed: true,
};
const OLD = {
  item_id: 51, file_id: 2, file_name: 'Lid.stl', quantity: 2, group_id: 1, group_name: 'Default Group',
  filament: { manufacturer: null, type: 'PETG', subtype: 'any', color: null }, source: 'item', job_id: 8,
  printer_name: 'Juno', model_uuid: null, model_label: null, process_profile: null,
  settings_as_printed: false,
};

function open(routes: Record<string, unknown>, onClose = vi.fn()) {
  const api = stubFetch({ 'GET /api/v1/projects/7/reprint': { project_id: 7, items: [PRINTED, OLD] }, ...routes });
  render(
    <MemoryRouter initialEntries={['/projects/7']}>
      <Routes>
        <Route path="/projects/7" element={<ReprintDialog projectId={asProjectId(7)} projectName="ACME brackets" onClose={onClose} />} />
        <Route path="/projects/:id/edit" element={<div>Builder</div>} />
      </Routes>
    </MemoryRouter>,
  );
  return { api, onClose };
}

describe('ReprintDialog', () => {
  it('shows each part with what it printed with, and says which have no print record', async () => {
    open({});
    const printed = await screen.findByTestId('reprint-item-50');
    expect(within(printed).getByText('Polymaker PLA silk #C0C0C0')).toBeTruthy();
    expect(within(printed).getByText('· Elegoo Centauri Carbon · 0.20mm Standard')).toBeTruthy();
    expect(within(printed).getByText('As printed')).toBeTruthy();
    const old = screen.getByTestId('reprint-item-51');
    expect(within(old).getByText('PETG any')).toBeTruthy();
    expect(within(old).getByText('Saved ask, no print record')).toBeTruthy();
    expect(screen.getByText(/2 files, 6 parts · 1 not as printed, check it/)).toBeTruthy();
  });

  it('names an empty profile "Printer default"', async () => {
    stubFetch({ 'GET /api/v1/projects/7/reprint': { project_id: 7, items: [{ ...PRINTED, process_profile: '' }] } });
    render(<MemoryRouter><ReprintDialog projectId={asProjectId(7)} projectName="P" onClose={vi.fn()} /></MemoryRouter>);
    expect(await screen.findByText('· Elegoo Centauri Carbon · Printer default')).toBeTruthy();
  });

  it('creates a reprint of only the ticked parts with their quantities and opens it in the Builder', async () => {
    const { api } = open({ 'POST /api/v1/projects/7/reprint': { id: 12, name: 'ACME brackets — reprint' } });
    await screen.findByTestId('reprint-item-50');
    fireEvent.click(screen.getByRole('checkbox', { name: 'Reprint Lid.stl' }));
    fireEvent.change(screen.getByRole('spinbutton', { name: 'Quantity of Bracket.stl' }), { target: { value: '3' } });
    fireEvent.click(screen.getByRole('button', { name: 'Create reprint' }));

    await waitFor(() => expect(api.to('POST', '/api/v1/projects/7/reprint')[0]?.body).toEqual({
      items: [{ item_id: 50, quantity: 3 }], name: null }));
    expect(await screen.findByText('Builder')).toBeTruthy();
  });

  it('cannot create with nothing picked', async () => {
    open({});
    await screen.findByTestId('reprint-item-50');
    fireEvent.click(screen.getByRole('checkbox', { name: 'Reprint Bracket.stl' }));
    fireEvent.click(screen.getByRole('checkbox', { name: 'Reprint Lid.stl' }));
    expect(screen.getByRole<HTMLButtonElement>('button', { name: 'Create reprint' }).disabled).toBe(true);
    expect(screen.getByText('Pick at least one part.')).toBeTruthy();
  });

  it('shows the server error and stays open', async () => {
    open({ 'POST /api/v1/projects/7/reprint': new Reply(404, { detail: 'Item 50 not found in project 7' }) });
    await screen.findByTestId('reprint-item-50');
    fireEvent.click(screen.getByRole('button', { name: 'Create reprint' }));
    expect(await screen.findByText(/Item 50 not found/)).toBeTruthy();
    expect(screen.queryByText('Builder')).toBeNull();
  });

  it('says when a print record exists but did not record which filament was this part\'s own', async () => {
    stubFetch({ 'GET /api/v1/projects/7/reprint': { project_id: 7, items: [{ ...PRINTED, source: 'no_match' }] } });
    render(<MemoryRouter><ReprintDialog projectId={asProjectId(7)} projectName="P" onClose={vi.fn()} /></MemoryRouter>);
    expect(await screen.findByText('Filament not recorded')).toBeTruthy();
    expect(screen.queryByText('As printed')).toBeNull();
  });

  it('does not claim "As printed" when the group keeps its own settings, and counts it to check', async () => {
    stubFetch({ 'GET /api/v1/projects/7/reprint': { project_id: 7, items: [{ ...PRINTED, settings_as_printed: false }] } });
    render(<MemoryRouter><ReprintDialog projectId={asProjectId(7)} projectName="P" onClose={vi.fn()} /></MemoryRouter>);
    expect(await screen.findByText('Filament as printed, group settings')).toBeTruthy();
    expect(screen.queryByText('As printed')).toBeNull();
    expect(screen.getByText(/1 not as printed, check it/)).toBeTruthy();
  });

  it('caps a quantity at the server limit', async () => {
    const { api } = open({ 'POST /api/v1/projects/7/reprint': { id: 12, name: 'x' } });
    await screen.findByTestId('reprint-item-50');
    fireEvent.change(screen.getByRole('spinbutton', { name: 'Quantity of Bracket.stl' }), { target: { value: '999999' } });
    fireEvent.click(screen.getByRole('checkbox', { name: 'Reprint Lid.stl' }));
    fireEvent.click(screen.getByRole('button', { name: 'Create reprint' }));
    await waitFor(() => expect(api.to('POST', '/api/v1/projects/7/reprint')[0]?.body).toEqual({
      items: [{ item_id: 50, quantity: 100000 }], name: null }));
  });

  it('lets a quantity be cleared while typing and sends at least 1', async () => {
    const { api } = open({ 'POST /api/v1/projects/7/reprint': { id: 12, name: 'x' } });
    await screen.findByTestId('reprint-item-50');
    const field = screen.getByRole<HTMLInputElement>('spinbutton', { name: 'Quantity of Bracket.stl' });
    fireEvent.change(field, { target: { value: '' } });
    expect(field.value).toBe('');
    fireEvent.change(field, { target: { value: '12' } });
    expect(field.value).toBe('12');
    fireEvent.change(screen.getByRole('spinbutton', { name: 'Quantity of Lid.stl' }), { target: { value: '' } });
    fireEvent.click(screen.getByRole('button', { name: 'Create reprint' }));
    await waitFor(() => expect(api.to('POST', '/api/v1/projects/7/reprint')[0]?.body).toEqual({
      items: [{ item_id: 50, quantity: 12 }, { item_id: 51, quantity: 1 }], name: null }));
  });

  it('moves focus into the dialog and shows errors as an alert', async () => {
    open({ 'POST /api/v1/projects/7/reprint': new Reply(422, { detail: 'Item 50 is picked twice' }) });
    expect(document.activeElement).toBe(screen.getByRole('dialog'));
    await screen.findByTestId('reprint-item-50');
    fireEvent.click(screen.getByRole('button', { name: 'Create reprint' }));
    expect((await screen.findByRole('alert')).textContent).toMatch(/picked twice/);
  });

  it('closes on Escape', async () => {
    const { onClose } = open({});
    await screen.findByTestId('reprint-item-50');
    await act(async () => {});
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(onClose).toHaveBeenCalled();
  });
});
