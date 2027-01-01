import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ScanSpoolModal } from './ScanSpoolModal';
import { decodeQrPhoto } from '../lib/qrDecode';
import { stubFetch } from '../test/fetchStub';
import { inventoryRoutes, mkPlugin, mkSpool } from '../test/inventoryFixtures';
import { stubNfc } from '../test/nfcFake';
import { resetPluginStore } from '../api/plugins';

vi.mock('../lib/qrDecode', async orig => ({ ...await orig<typeof import('../lib/qrDecode')>(), decodeQrPhoto: vi.fn() }));

const SPOOL = mkSpool('12', {
  remaining_g: 412.4, location: 'Shelf B · Bin 3',
  material: { vendor: 'ELEGOO', name: 'Sky Blue PLA', material: 'PLA', color_hex: '#87CEEB', profile_links: { 'Bambu X1': ['ELEGOO PLA @X1'] } },
});
// The provider decodes labels: `s-<n>` / a bare number / the QR payload name spool <n>; anything else is not a code.
const resolve = (call: { body: unknown }) => {
  const m = String((call.body as { text: string }).text).trim().match(/(\d+)$/);
  return { spool_ref: m ? m[1] : null, material_ref: null };
};
const PRINTER = {
  id: 1, name: 'Forge', printer_type: 'bambu', connection_config: {}, awaiting_plate_clear: false, orca_printer_profiles: [],
  machine_profile: 'Bambu X1', enabled: true, queue_on: true,
  loaded_filaments: [
    { slot: 0, filament_id: null, name: 'Old PETG', type: 'PETG', color: '#000000' },
    { slot: 1, filament_id: null, name: 'Mid', type: 'PLA', color: '#ffffff', inventory: { provider: 'spoolman', spool_ref: '3' } },
  ],
};
const ROUTES = {
  ...inventoryRoutes({ spools: [SPOOL, { ...SPOOL, ref: '13', location: null }] }),
  'POST /api/v1/inventory/resolve-label': resolve,
  'GET /api/v1/printers': [PRINTER],
  'GET /api/v1/printers/1': PRINTER,
  'PATCH /api/v1/printers/1': PRINTER,
};

const open = (over: Record<string, unknown> = {}) => {
  const api = stubFetch({ ...ROUTES, ...over });
  const onAssigned = vi.fn(); const onClose = vi.fn();
  render(<ScanSpoolModal onClose={onClose} onAssigned={onAssigned} />);
  return { api, onAssigned, onClose };
};
const enterCode = async (code: string) => {
  const input = await screen.findByLabelText('Spool code');
  await waitFor(() => expect(screen.queryByText('Loading spools…')).toBeNull());
  await userEvent.type(input, code);
};

describe('ScanSpoolModal', () => {
  afterEach(() => { vi.unstubAllGlobals(); resetPluginStore(); });

  it('resolves a typed label payload to the spool, with its location and what is left', async () => {
    open();
    await enterCode('web+label:s-12');

    const card = within(await screen.findByTestId('scanned-spool'));
    expect(card.getByText('#12 ELEGOO Sky Blue PLA · PLA')).toBeTruthy();
    expect(card.getByText('412g left · Stored at Shelf B · Bin 3')).toBeTruthy();
  });

  it('loads the spool into the chosen slot: filament fields copied, spool linked, other slots untouched', async () => {
    const { api, onAssigned } = open();
    await enterCode('12');
    await userEvent.selectOptions(await screen.findByLabelText('Printer'), 'Forge');
    await userEvent.selectOptions(screen.getByLabelText('Slot'), 'T0 — Old PETG');
    await userEvent.click(screen.getByRole('button', { name: 'Load into printer' }));

    await screen.findByRole('status');
    expect(api.to('PATCH', '/api/v1/printers/1')[0]!.body).toEqual({ loaded_filaments: [
      { slot: 0, filament_id: null, name: 'ELEGOO Sky Blue PLA', manufacturer: 'ELEGOO', type: 'PLA', subtype: 'standard', color: '#87CEEB',
        inventory: { provider: 'spoolman', spool_ref: '12' }, filament_profile: 'ELEGOO PLA @X1' },
      PRINTER.loaded_filaments[1],
    ] });
    expect(screen.getByRole('status').textContent).toBe('Loaded ELEGOO Sky Blue PLA into Forge.');
    expect(onAssigned).toHaveBeenCalledTimes(1);
  });

  it('says so when the spool is loaded in Themis but the printer did not take it', async () => {
    open({ 'PATCH /api/v1/printers/1': { ...PRINTER, slot_writes: [{ slot: 0, error: 'The printer is printing.' }] } });
    await enterCode('12');
    await userEvent.selectOptions(await screen.findByLabelText('Printer'), 'Forge');
    await userEvent.selectOptions(screen.getByLabelText('Slot'), 'T0 — Old PETG');
    await userEvent.click(screen.getByRole('button', { name: 'Load into printer' }));
    expect((await screen.findByRole('alert')).textContent).toBe('Saved, but slot 1 was not set on the printer. The printer is printing.');
    expect(screen.getByRole('status').textContent).toBe('Loaded ELEGOO Sky Blue PLA into Forge.');
  });

  it('builds the update from the printer as it is when you press Load, not as it was when the dialog opened', async () => {
    const amsUpdate = { ...PRINTER, loaded_filaments: [PRINTER.loaded_filaments[0], { ...PRINTER.loaded_filaments[1], name: 'Changed by AMS' }] };
    const { api } = open({ 'GET /api/v1/printers/1': amsUpdate });
    await enterCode('12');
    await userEvent.selectOptions(await screen.findByLabelText('Printer'), 'Forge');
    await userEvent.selectOptions(screen.getByLabelText('Slot'), 'T0 — Old PETG');
    await userEvent.click(screen.getByRole('button', { name: 'Load into printer' }));

    await screen.findByRole('status');
    const sent = (api.to('PATCH', '/api/v1/printers/1')[0]!.body as { loaded_filaments: { name: string }[] }).loaded_filaments;
    expect(sent[1]!.name).toBe('Changed by AMS');     // the other slot keeps its latest state
  });

  it('can add the spool as a new slot after the existing ones', async () => {
    const { api } = open();
    await enterCode('s-13');
    await userEvent.selectOptions(await screen.findByLabelText('Printer'), 'Forge');
    await userEvent.click(screen.getByRole('button', { name: 'Load into printer' }));

    await screen.findByRole('status');
    const sent = (api.to('PATCH', '/api/v1/printers/1')[0]!.body as { loaded_filaments: { slot: number; inventory?: { spool_ref: string } }[] }).loaded_filaments;
    expect(sent.map(s => s.slot)).toEqual([0, 1, 2]);
    expect(sent[2]!.inventory?.spool_ref).toBe('13');
  });

  it('says so when the code is not a spool code or the spool is unknown, and offers no printer yet', async () => {
    open();
    await enterCode('banana');
    expect(await screen.findByText(/doesn’t look like a spool code of the active inventory/)).toBeTruthy();

    await userEvent.clear(screen.getByLabelText('Spool code'));
    await userEvent.type(screen.getByLabelText('Spool code'), '999');
    expect(await screen.findByText('Spool #999 isn’t in the inventory.')).toBeTruthy();
    expect(screen.queryByLabelText('Printer')).toBeNull();
  });

  it('keeps the dialog open with the error when the printer update fails', async () => {
    const { onAssigned } = open({ 'PATCH /api/v1/printers/1': () => { throw new Error('boom'); } });
    await enterCode('12');
    await userEvent.selectOptions(await screen.findByLabelText('Printer'), 'Forge');
    await userEvent.click(screen.getByRole('button', { name: 'Load into printer' }));

    expect((await screen.findByRole('alert')).textContent).toBeTruthy();
    expect(onAssigned).not.toHaveBeenCalled();
    expect(screen.queryByRole('status')).toBeNull();
  });

  it('a scanned label fills in the code, finds the spool and closes the scanner', async () => {
    vi.mocked(decodeQrPhoto).mockResolvedValue('web+label:s-12');
    open();
    await userEvent.click(await screen.findByRole('button', { name: /Scan QR code/ }));
    fireEvent.change(screen.getByLabelText('Photo of the QR code'), { target: { files: [new File(['x'], 'l.png', { type: 'image/png' })] } });
    expect(await screen.findByTestId('scanned-spool')).toBeTruthy();
    expect(screen.getByLabelText<HTMLInputElement>('Spool code').value).toBe('web+label:s-12');
    expect(screen.queryByRole('button', { name: /Take a photo/ })).toBeNull();
  });

  it('loads the spool whose NFC tag is held to the phone', async () => {
    const nfc = stubNfc();
    const { api } = open({ ...inventoryRoutes({ plugin: mkPlugin({ id: 'spoolman', capabilities: ['LABEL_SCAN', 'TAG_LINKS'] }), spools: [SPOOL, { ...SPOOL, ref: '13' }] }),
      'POST /api/v1/inventory/tags/resolve': { uid: '04A1B2C3', spool_ref: '13' } });
    await userEvent.click(await screen.findByRole('button', { name: 'Scan NFC tag' }));
    await nfc.tap('04:a1:b2:c3');
    expect((await screen.findByTestId('scanned-spool')).textContent).toContain('#13');
    await userEvent.selectOptions(screen.getByLabelText('Printer'), 'Forge');
    await userEvent.click(screen.getByRole('button', { name: 'Load into printer' }));
    await screen.findByRole('status');
    const sent = (api.to('PATCH', '/api/v1/printers/1')[0]!.body as { loaded_filaments: { inventory?: { spool_ref: string } }[] }).loaded_filaments;
    expect(sent[2]!.inventory?.spool_ref).toBe('13');
  });

  it('a code typed after a tag replaces the spool', async () => {
    const nfc = stubNfc();
    open({ ...inventoryRoutes({ plugin: mkPlugin({ id: 'spoolman', capabilities: ['LABEL_SCAN', 'TAG_LINKS'] }), spools: [SPOOL, { ...SPOOL, ref: '13' }] }),
      'POST /api/v1/inventory/tags/resolve': { uid: '04A1B2C3', spool_ref: '13' } });
    await userEvent.click(await screen.findByRole('button', { name: 'Scan NFC tag' }));
    await nfc.tap('04:a1:b2:c3');
    await screen.findByTestId('scanned-spool');
    await enterCode('12');
    await waitFor(() => expect(screen.getByTestId('scanned-spool').textContent).toContain('#12'));
  });

  it('says when the code is for a filament instead of a spool', async () => {
    open({ 'POST /api/v1/inventory/resolve-label': { spool_ref: null, material_ref: '4' } });
    await enterCode('x');
    expect(await screen.findByText(/That code is for a filament/)).toBeTruthy();
  });

  it('offers scanning in every browser: without camera access, from a photo', async () => {
    open();
    await userEvent.click(await screen.findByRole('button', { name: /Scan QR code/ }));
    expect(screen.getByRole('button', { name: /Take a photo/ })).toBeTruthy();   // jsdom has no mediaDevices
  });
});
