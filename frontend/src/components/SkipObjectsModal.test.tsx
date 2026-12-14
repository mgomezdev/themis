import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { SkipObjectsModal } from './SkipObjectsModal';
import { Reply, stubFetch } from '../test/fetchStub';
import { asPrinterId } from '../api/ids';

const LABELS = ['bracket_id_0_copy_0', 'bracket_id_0_copy_1', 'lid_id_1_copy_0', 'clip_id_2_copy_0'];
const square = (x: number): [number, number][] => [[x, 10], [x + 20, 10], [x + 20, 30], [x, 30]];
const states = ['printing', 'printing', 'skipped', 'done'] as const;
const objects = (over: Record<string, string> = {}) => LABELS.map((label, i) => ({
  label, footprint: { polygon: square(10 + 40 * i) }, state: over[label] ?? states[i],
}));
const VIEW = { job_id: 5, bed: { width: 200, depth: 200, origin: { x: 0, y: 0 } }, objects: objects() };
const row = (label: string) => screen.getAllByRole('button').find(b => b.getAttribute('data-label') === label)!;
const stateOf = (label: string) => row(label).querySelector('.plate-map-state')!.textContent;
const PID = asPrinterId(1);

afterEach(() => vi.unstubAllGlobals());

describe('SkipObjectsModal (BIZ-396)', () => {
  it('selects printing objects from the list, sends nothing until confirmed, then skips exactly those', async () => {
    const api = stubFetch({
      'GET /api/v1/printers/1/print-objects': VIEW,
      'POST /api/v1/printers/1/skip-objects': { ...VIEW, objects: objects({ bracket_id_0_copy_1: 'skipped' }) },
    });
    render(<SkipObjectsModal printerId={PID} onClose={() => {}} />);
    await screen.findByRole('list', { name: 'Objects' });

    fireEvent.click(row('bracket_id_0_copy_1'));
    expect(stateOf('bracket_id_0_copy_1')).toBe('To skip');            // highlighted as selected, on the map and in the list
    fireEvent.click(row('bracket_id_0_copy_0'));
    fireEvent.click(row('bracket_id_0_copy_0'));                         // a second click deselects
    expect(stateOf('bracket_id_0_copy_0')).toBe('Printing');

    fireEvent.click(screen.getByRole('button', { name: /Skip 1 object/ }));
    expect(api.to('POST', '/api/v1/printers/1/skip-objects')).toHaveLength(0);   // asked, not sent
    fireEvent.click(screen.getByRole('button', { name: 'Confirm skip' }));

    await waitFor(() => expect(stateOf('bracket_id_0_copy_1')).toBe('Skipped'));
    expect(api.to('POST', '/api/v1/printers/1/skip-objects')[0]!.body).toEqual({ labels: ['bracket_id_0_copy_1'] });
  });

  it('skipped and finished objects cannot be picked', async () => {
    stubFetch({ 'GET /api/v1/printers/1/print-objects': VIEW });
    render(<SkipObjectsModal printerId={PID} onClose={() => {}} />);
    await screen.findByRole('list', { name: 'Objects' });
    expect(row('lid_id_1_copy_0').getAttribute('aria-disabled')).toBe('true');
    expect(row('clip_id_2_copy_0').getAttribute('aria-disabled')).toBe('true');
    fireEvent.click(row('lid_id_1_copy_0'));
    expect(stateOf('lid_id_1_copy_0')).toBe('Skipped');
    expect(screen.getByRole<HTMLButtonElement>('button', { name: /Skip\s+objects/ }).disabled).toBe(true);
  });

  it('Back returns to selecting without sending', async () => {
    const api = stubFetch({ 'GET /api/v1/printers/1/print-objects': VIEW });
    render(<SkipObjectsModal printerId={PID} onClose={() => {}} />);
    await screen.findByRole('list', { name: 'Objects' });
    fireEvent.click(row('bracket_id_0_copy_0'));
    fireEvent.click(screen.getByRole('button', { name: /Skip 1 object/ }));
    fireEvent.click(screen.getByRole('button', { name: 'Back' }));
    expect(screen.queryByRole('button', { name: 'Confirm skip' })).toBeNull();
    expect(api.to('POST', '/api/v1/printers/1/skip-objects')).toHaveLength(0);
  });

  it('shows the server’s refusal and keeps the selection', async () => {
    stubFetch({
      'GET /api/v1/printers/1/print-objects': VIEW,
      'POST /api/v1/printers/1/skip-objects': new Reply(502, { detail: 'Printer rejected the command' }),
    });
    render(<SkipObjectsModal printerId={PID} onClose={() => {}} />);
    await screen.findByRole('list', { name: 'Objects' });
    fireEvent.click(row('bracket_id_0_copy_0'));
    fireEvent.click(screen.getByRole('button', { name: /Skip 1 object/ }));
    fireEvent.click(screen.getByRole('button', { name: 'Confirm skip' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(/rejected/);
    expect(stateOf('bracket_id_0_copy_0')).toBe('To skip');
  });

  it('after a refusal, reloads the plate and drops picks that can no longer be skipped', async () => {
    const routes: Record<string, unknown> = {
      'GET /api/v1/printers/1/print-objects': VIEW,
      'POST /api/v1/printers/1/skip-objects': new Reply(502, { detail: 'Printer rejected the command for: bracket_id_0_copy_1' }),
    };
    stubFetch(routes);
    render(<SkipObjectsModal printerId={PID} onClose={() => {}} />);
    await screen.findByRole('list', { name: 'Objects' });
    fireEvent.click(row('bracket_id_0_copy_0'));
    fireEvent.click(row('bracket_id_0_copy_1'));
    // Part of the send went through: the printer now reports the first one skipped.
    routes['GET /api/v1/printers/1/print-objects'] = { ...VIEW, objects: objects({ bracket_id_0_copy_0: 'skipped' }) };
    fireEvent.click(screen.getByRole('button', { name: /Skip 2 objects/ }));
    fireEvent.click(screen.getByRole('button', { name: 'Confirm skip' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(/bracket_id_0_copy_1/);
    await waitFor(() => expect(stateOf('bracket_id_0_copy_0')).toBe('Skipped'));
    expect(stateOf('bracket_id_0_copy_1')).toBe('To skip');
    expect(screen.getByRole('button', { name: /Skip 1 object/ })).toBeTruthy();
  });

  it('Escape closes it', async () => {
    stubFetch({ 'GET /api/v1/printers/1/print-objects': VIEW });
    const onClose = vi.fn();
    render(<SkipObjectsModal printerId={PID} onClose={onClose} />);
    await screen.findByRole('list', { name: 'Objects' });
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('says so when the print has no object map', async () => {
    stubFetch({ 'GET /api/v1/printers/1/print-objects': { job_id: null, bed: null, objects: [] } });
    render(<SkipObjectsModal printerId={PID} onClose={() => {}} />);
    expect(await screen.findByText(/no object map/)).toBeTruthy();
  });
});
