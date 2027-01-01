import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { FilamentPicker } from './FilamentPicker';
import { asPrinterId } from '../../api/ids';
import { resetPluginStore } from '../../api/plugins';
import { stubFetch, type Call } from '../../test/fetchStub';
import { inventoryRoutes, mkSpool } from '../../test/inventoryFixtures';

const SLOT = { slot: 0, position_id: '0', filament_id: null, name: 'PLA', type: 'PLA', subtype: 'standard', color: '#FFFFFF', reported: true };
const BOUND = { ...SLOT, inventory: { provider: 'spoolman', spool_ref: '2' } };
const printer = (slot: object) => ({ id: 7, name: 'Ventus', machine_profile: null, loaded_filaments: [slot] });

const open = (writes: { slot: number; error: string | null }[], setError: string | null = null) => {
  let now: object = SLOT;
  const api = stubFetch({
    ...inventoryRoutes({ spools: [mkSpool('2', { material: { vendor: 'ELEGOO', name: 'Sky Blue', material: 'PLA', color_hex: '#27B2D0' } })] }),
    'GET /api/v1/printers/7': () => printer(now),
    'GET /api/v1/printers/7/profiles': { print_profiles: [], filament_profiles: [] },
    'GET /api/v1/printers/7/slot-conflicts': () => ({ conflicts: now === BOUND ? [0] : [], writable: true }),
    'PATCH /api/v1/printers/7': (_: Call) => { now = BOUND; return { ...printer(BOUND), slot_writes: writes }; },
    'POST /api/v1/printers/7/slots/0/set-on-printer': () => {
      if (!setError) now = { ...BOUND, color: '#27B2D0' };
      return { slot: 0, error: setError };
    },
  });
  const onClose = vi.fn(); const onSaved = vi.fn();
  render(<FilamentPicker printerId={asPrinterId(7)} onClose={onClose} onSaved={onSaved} />);
  return { api, onClose, onSaved };
};
const save = async () => userEvent.click(await screen.findByRole('button', { name: 'Save filaments' }));

describe('FilamentPicker and the printer’s own slots', () => {
  afterEach(() => { vi.unstubAllGlobals(); resetPluginStore(); });

  it('closes when the printer took the spool', async () => {
    const { onSaved } = open([{ slot: 0, error: null }]);
    await save();
    await waitFor(() => expect(onSaved).toHaveBeenCalledTimes(1));
  });

  it('stays open with the reason when it did not, and can send the slot again', async () => {
    const { api, onSaved, onClose } = open([{ slot: 0, error: 'The printer is printing.' }]);
    await save();
    expect((await screen.findByRole('alert')).textContent).toBe('Saved, but slot 1 was not set on the printer. The printer is printing.');
    expect(onSaved).not.toHaveBeenCalled();
    await userEvent.click(await screen.findByRole('button', { name: 'Set it on the printer' }));
    await waitFor(() => expect(screen.queryByRole('alert')).toBeNull());
    expect(screen.queryByTestId('slot-conflict')).toBeNull();
    expect(api.to('POST', '/api/v1/printers/7/slots/0/set-on-printer')).toHaveLength(1);
    await userEvent.click(screen.getByRole('button', { name: 'Close' }));
    expect([onSaved.mock.calls.length, onClose.mock.calls.length]).toEqual([1, 0]);
  });

  it('shows the printer’s reason next to the slot when sending it again fails too', async () => {
    open([{ slot: 0, error: 'The printer is printing.' }], 'The printer is offline.');
    await save();
    await userEvent.click(await screen.findByRole('button', { name: 'Set it on the printer' }));
    expect(await screen.findByText('The printer is offline.')).toBeTruthy();
    expect(screen.getByTestId('slot-conflict')).toBeTruthy();
  });

  it('keeps the other slot’s reason when one of two is set, and a row edited while the printer is asked', async () => {
    const two = [BOUND, { ...BOUND, slot: 1, position_id: '1' }];
    let answer!: (v: unknown) => void;
    stubFetch({
      ...inventoryRoutes({ spools: [mkSpool('2', { material: { material: 'PLA', color_hex: '#27B2D0' } })] }),
      'GET /api/v1/printers/7': { ...printer(BOUND), loaded_filaments: two.map(s => ({ ...s, color: '#27B2D0' })) },
      'GET /api/v1/printers/7/profiles': { print_profiles: [], filament_profiles: ['Generic PLA'] },
      'GET /api/v1/printers/7/slot-conflicts': { conflicts: [0, 1], undescribed: [], writable: true },
      'PATCH /api/v1/printers/7': { ...printer(BOUND), loaded_filaments: two, slot_writes: [{ slot: 0, error: 'Reason A.' }, { slot: 1, error: 'Reason B.' }] },
      'POST /api/v1/printers/7/slots/0/set-on-printer': () => new Promise(r => { answer = r; }),
    });
    render(<FilamentPicker printerId={asPrinterId(7)} onClose={vi.fn()} onSaved={vi.fn()} />);
    await save();
    expect((await screen.findByRole('alert')).textContent).toMatch(/Reason A.*Reason B/);
    await userEvent.click((await screen.findAllByRole('button', { name: 'Set it on the printer' }))[0]!);
    const profile = (await screen.findAllByLabelText<HTMLSelectElement>('Filament profile for slot 1'))[0]!;
    await userEvent.selectOptions(profile, 'Generic PLA');
    answer({ slot: 0, error: null });
    await waitFor(() => expect(screen.getByRole('alert').textContent).not.toMatch(/Reason A/));
    expect(screen.getByRole('alert').textContent).toMatch(/Reason B/);
    expect(profile.value).toBe('Generic PLA');
  });
});
