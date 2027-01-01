import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { SlotSpoolPicker } from './SlotSpoolPicker';
import type { LoadedFilament } from '../api/printers';
import { inventoryRoutes, mkPlugin, mkSpool } from '../test/inventoryFixtures';
import { stubNfc } from '../test/nfcFake';
import { stubFetch } from '../test/fetchStub';
import { decodeQrPhoto } from '../lib/qrDecode';

vi.mock('../lib/qrDecode', async orig => ({ ...await orig<typeof import('../lib/qrDecode')>(), decodeQrPhoto: vi.fn() }));

const baseSlot: LoadedFilament = {
  slot: 0, filament_id: null, name: 'Slot 1', type: '', color: '', filament_profile: null, inventory: null,
};
const bound = (ref: string, provider = 'p1'): LoadedFilament => ({ ...baseSlot, inventory: { provider, spool_ref: ref }, type: 'PLA' });

const spool2 = mkSpool('2', {
  remaining_g: 324,
  material: { vendor: 'ELEGOO', name: 'Sky Blue PLA', material: 'PLA', color_hex: '#87CEEB', profile_links: { 'Bambu X1': ['ELEGOO PLA @BBL X1C'] } },
});
const spool5 = mkSpool('5', { remaining_g: 980, material: { vendor: 'Bambu', name: 'Basic Black PETG', material: 'PETG', color_hex: '#111111' } });

const spools = [spool2, spool5];
const filamentProfiles = ['Generic PLA', 'Bambu PLA Basic @BBL X1C', 'ELEGOO PLA @BBL X1C'];
const picker = (slot: LoadedFilament, over: Partial<React.ComponentProps<typeof SlotSpoolPicker>> = {}) => (
  <SlotSpoolPicker slot={slot} printerPreset={null} provider="p1" spools={spools} filamentProfiles={filamentProfiles} onChange={vi.fn()} {...over} />
);

describe('SlotSpoolPicker', () => {
  it('shows Custom fields when no spools provided (no inventory provider)', () => {
    render(picker(baseSlot, { spools: [] }));
    expect(screen.getByPlaceholderText('Type (e.g. PLA)')).toBeTruthy();
    expect(screen.getByPlaceholderText('Color (e.g. white)')).toBeTruthy();
    expect(screen.queryByPlaceholderText('Search spools…')).toBeNull();
  });

  it('shows spool combobox when spools are available', () => {
    render(picker(baseSlot));
    expect(screen.getByPlaceholderText('Search spools…')).toBeTruthy();
  });

  it('filters spools by name/vendor/material as user types', async () => {
    const user = userEvent.setup();
    render(picker(baseSlot));
    await user.click(screen.getByPlaceholderText('Search spools…'));
    await user.type(screen.getByPlaceholderText('Search spools…'), 'ELEGOO');
    expect(screen.getByText('#2 ELEGOO Sky Blue PLA PLA')).toBeTruthy();
    expect(screen.queryByText('#5 Bambu Basic Black PETG PETG')).toBeNull();
  });

  it('binds the picked spool as {provider, spool_ref} with its type and colour', async () => {
    const onChange = vi.fn();
    const user = userEvent.setup();
    render(picker(baseSlot, { onChange }));
    await user.click(screen.getByPlaceholderText('Search spools…'));
    fireEvent.mouseDown(screen.getByText('#2 ELEGOO Sky Blue PLA PLA'));
    expect(onChange).toHaveBeenCalledWith(expect.objectContaining({
      inventory: { provider: 'p1', spool_ref: '2' }, type: 'PLA', color: '#87CEEB',
    }));
  });

  it('shows the selected spool with its remaining weight', () => {
    render(picker(bound('2')));
    expect(screen.getByText(/324g left/)).toBeTruthy();
    expect(screen.getByText(/#2 ELEGOO Sky Blue PLA PLA/)).toBeTruthy();
  });

  it('offers to set a conflicting slot on the printer, and shows why the printer did not take it', async () => {
    const setOnPrinter = vi.fn<() => Promise<void>>().mockRejectedValueOnce(new Error('The printer is printing.')).mockResolvedValueOnce();
    render(picker(bound('2'), { conflict: true, setOnPrinter }));
    await userEvent.click(screen.getByRole('button', { name: 'Set it on the printer' }));
    expect((await screen.findByRole('alert')).textContent).toBe('The printer is printing.');
    await userEvent.click(screen.getByRole('button', { name: 'Set it on the printer' }));
    await waitFor(() => expect(screen.queryByRole('alert')).toBeNull());
    expect(setOnPrinter).toHaveBeenCalledTimes(2);
  });

  it('offers it for a bound slot the printer has no filament for', async () => {
    const setOnPrinter = vi.fn(() => Promise.resolve());
    render(picker(bound('2'), { undescribed: true, setOnPrinter }));
    expect(screen.getByTestId('slot-undescribed').textContent).toMatch(/no filament set for this slot/);
    await userEvent.click(screen.getByRole('button', { name: 'Set it on the printer' }));
    expect(setOnPrinter).toHaveBeenCalledTimes(1);
  });

  it('does not offer it when the printer can not be set from Themis, or there is no conflict', () => {
    const { rerender } = render(picker(bound('2'), { conflict: true }));
    expect(screen.queryByRole('button', { name: 'Set it on the printer' })).toBeNull();
    rerender(picker(bound('2'), { setOnPrinter: vi.fn() }));
    expect(screen.queryByRole('button', { name: 'Set it on the printer' })).toBeNull();
  });

  it('marks a weight the provider has not received yet', () => {
    render(picker(bound('2'), { spools: [{ ...spool2, unsynced: true }, spool5] }));
    expect(screen.getByText(/324g left · not yet synced/)).toBeTruthy();
  });

  it('unbinds with inventory: null when cleared', async () => {
    const onChange = vi.fn();
    render(picker(bound('2'), { onChange }));
    await userEvent.setup().click(screen.getByLabelText('Clear spool selection'));
    expect(onChange).toHaveBeenCalledWith({ inventory: null, filament_profile: null });
  });

  it('shows a warning badge and Custom fields in degraded mode (spool not in list)', () => {
    render(picker(bound('99')));
    expect(screen.getByText(/Spool #99 not found in the inventory/)).toBeTruthy();
    expect(screen.getByPlaceholderText('Type (e.g. PLA)')).toBeTruthy();
  });

  it("explains a spool that belongs to another inventory instead of matching its ref here", () => {
    render(picker(bound('2', 'other')));                      // ref "2" exists in this provider, but it is not THIS spool
    expect(screen.getByText(/belongs to another inventory \(other\)/)).toBeTruthy();
    expect(screen.queryByText(/324g left/)).toBeNull();
  });

  it('still reads a slot bound only through the legacy mirror key', () => {
    render(picker({ ...baseSlot, inventory: undefined, spoolman_spool_id: '2' }, { provider: 'spoolman' }));
    expect(screen.getByText(/324g left/)).toBeTruthy();
  });

  it('shows resolved orca profiles dropdown when printerPreset matches', () => {
    render(picker(bound('2'), { printerPreset: 'Bambu X1' }));
    expect(screen.getByRole('option', { name: 'ELEGOO PLA @BBL X1C' })).toBeTruthy();
    expect(screen.queryByRole('option', { name: 'Generic PLA' })).toBeNull();
  });

  it('shows Custom fields and combobox when spools are available but no spool selected', () => {
    render(picker(baseSlot));
    expect(screen.getByPlaceholderText('Search spools…')).toBeTruthy();
    expect(screen.getByPlaceholderText('Type (e.g. PLA)')).toBeTruthy();
    expect(screen.getByPlaceholderText('Color (e.g. white)')).toBeTruthy();
  });

  it('falls back to full filamentProfiles when no profile links match', () => {
    render(picker(bound('5'), { printerPreset: 'Bambu X1' }));
    expect(screen.getByText(/No mapped profiles/)).toBeTruthy();
    expect(screen.getByRole('option', { name: 'Generic PLA' })).toBeTruthy();
  });

  it('shows where each spool is stored and what is left, in the list and once chosen', async () => {
    const located = [{ ...spool2, location: ' Shelf B · Bin 3 ' }, spool5];
    const { rerender } = render(picker(baseSlot, { spools: located }));
    await userEvent.click(screen.getByPlaceholderText('Search spools…'));
    expect(screen.getByText('Shelf B · Bin 3 · 324g left')).toBeTruthy();   // trimmed location + grams
    expect(screen.getByText('980g left')).toBeTruthy();                      // no location → grams only

    rerender(picker(bound('2'), { spools: located }));
    expect(screen.getByTestId('spool-location').textContent).toBe('Stored at Shelf B · Bin 3');
  });

  it('shows no location line for a spool without one', () => {
    render(picker(bound('5')));
    expect(screen.queryByTestId('spool-location')).toBeNull();
  });

  it('a hand-entered slot edits the whole tuple; a type always gets a subtype (plain unless chosen)', () => {
    const onChange = vi.fn();
    render(picker(baseSlot, { spools: [], onChange }));
    fireEvent.change(screen.getByLabelText('Manufacturer for slot 1'), { target: { value: 'Acme' } });
    expect(onChange).toHaveBeenLastCalledWith({ manufacturer: 'Acme' });
    expect(screen.getByLabelText('Subtype for slot 1')).toBeDisabled();                   // no type yet
    fireEvent.change(screen.getByLabelText('Type for slot 1'), { target: { value: 'PETG' } });
    expect(onChange).toHaveBeenLastCalledWith({ type: 'PETG', subtype: 'standard' });
  });

  it('the subtype choice of a typed slot is stored, and "any" is not offered (a slot has a real subtype)', () => {
    const onChange = vi.fn();
    render(picker({ ...baseSlot, type: 'PLA', subtype: 'standard' }, { spools: [], onChange }));
    const sel = screen.getByLabelText<HTMLSelectElement>('Subtype for slot 1');
    expect([...sel.options].map(o => o.value)).not.toContain('any');
    fireEvent.change(sel, { target: { value: 'silk' } });
    expect(onChange).toHaveBeenLastCalledWith({ subtype: 'silk' });
  });

  it('flags a bound slot whose spool differs from what the printer reports, and offers to unbind', async () => {
    const onChange = vi.fn();
    render(picker(bound('2'), { conflict: true, onChange }));
    expect(screen.getByTestId('slot-conflict').textContent).toMatch(/differs from what the printer reports/);
    await userEvent.click(screen.getByLabelText('Clear spool selection'));
    expect(onChange).toHaveBeenCalledWith({ inventory: null, filament_profile: null });
  });

  it('shows no conflict flag when the slot agrees (or is hand-entered)', () => {
    render(picker(bound('2'), { conflict: false }));
    expect(screen.queryByTestId('slot-conflict')).toBeNull();
    render(picker(baseSlot, { spools: [], conflict: true }));
    expect(screen.queryByTestId('slot-conflict')).toBeNull();
  });
});

describe('SlotSpoolPicker by link or label', () => {
  afterEach(() => vi.unstubAllGlobals());
  const SEARCH = 'Search spools or paste a link…';
  const hits: Record<string, { spool_ref: string | null; material_ref: string | null }> = {
    'http://inv/spool/5': { spool_ref: '5', material_ref: null }, 'http://inv/spool/77': { spool_ref: '77', material_ref: null },
    'http://inv/filament/m2': { spool_ref: null, material_ref: 'm2' },
  };
  const NONE = { spool_ref: null, material_ref: null };
  const stub = () => stubFetch({ 'POST /api/v1/inventory/resolve-label': (c: { body: unknown }) => hits[(c.body as { text: string }).text] ?? NONE });
  const paste = async (text: string) => {
    await userEvent.click(screen.getByPlaceholderText(SEARCH));
    await userEvent.paste(text);
  };
  const scan = async (text: string) => {
    vi.mocked(decodeQrPhoto).mockResolvedValue(text);
    await userEvent.click(screen.getByRole('button', { name: 'Scan a spool label' }));
    fireEvent.change(screen.getByLabelText('Photo of the QR code'), { target: { files: [new File(['x'], 'l.png', { type: 'image/png' })] } });
  };

  it('a pasted spool link offers just that spool, and Enter binds it', async () => {
    stub();
    const onChange = vi.fn();
    render(picker(baseSlot, { canScan: true, onChange }));
    await paste('http://inv/spool/5');
    expect(await screen.findByText('#5 Bambu Basic Black PETG PETG')).toBeTruthy();
    expect(screen.queryByText('#2 ELEGOO Sky Blue PLA PLA')).toBeNull();
    expect(onChange).not.toHaveBeenCalled();                    // a half-typed link must not bind anything
    await userEvent.keyboard('{Enter}');
    expect(onChange).toHaveBeenCalledWith(expect.objectContaining({ inventory: { provider: 'p1', spool_ref: '5' }, type: 'PETG' }));
  });

  it('a pasted filament link lists the spools of that filament', async () => {
    stub();
    render(picker(baseSlot, { canScan: true }));
    await paste('http://inv/filament/m2');
    expect(await screen.findByText('#2 ELEGOO Sky Blue PLA PLA')).toBeTruthy();
    expect(screen.queryByText('#5 Bambu Basic Black PETG PETG')).toBeNull();
  });

  it('binds the spool whose NFC tag is held to the phone', async () => {
    const nfc = stubNfc();
    stubFetch({ ...inventoryRoutes({ plugin: mkPlugin({ id: 'p1', capabilities: ['TAG_LINKS'] }), spools: [spool2, spool5] }),
      'POST /api/v1/inventory/tags/resolve': { uid: '04A1B2C3', spool_ref: '5' } });
    const onChange = vi.fn();
    render(picker(baseSlot, { onChange }));
    await userEvent.click(await screen.findByRole('button', { name: "Scan a spool's NFC tag" }));
    await nfc.tap('04:a1:b2:c3');
    await waitFor(() => expect(onChange).toHaveBeenCalledWith(expect.objectContaining({ inventory: { provider: 'p1', spool_ref: '5' }, type: 'PETG' })));
  });

  it('says why a link gives nothing: an unknown spool, or not a link of the inventory', async () => {
    stub();
    render(picker(baseSlot, { canScan: true }));
    await paste('http://inv/spool/77');
    expect(await screen.findByText('Spool #77 isn’t in the inventory.')).toBeTruthy();
    await userEvent.clear(screen.getByPlaceholderText(SEARCH));
    await userEvent.paste('https://shop.test/pla');
    expect(await screen.findByText(/isn’t a spool or filament of the active inventory/)).toBeTruthy();
  });

  it('plain words are still a text search and ask the provider nothing', async () => {
    const api = stub();
    render(picker(baseSlot, { canScan: true }));
    await paste('ELEGOO');
    expect(screen.getByText('#2 ELEGOO Sky Blue PLA PLA')).toBeTruthy();
    await new Promise(r => setTimeout(r, 300));               // past the lookup's typing pause
    expect(api.to('POST', '/api/v1/inventory/resolve-label')).toHaveLength(0);
  });

  it('a scanned spool is bound at once, also over the spool that was there', async () => {
    stub();
    const onChange = vi.fn();
    render(picker(bound('2'), { canScan: true, onChange }));
    await scan('http://inv/spool/5');
    await waitFor(() => expect(onChange).toHaveBeenCalledWith(expect.objectContaining({ inventory: { provider: 'p1', spool_ref: '5' } })));
  });

  it('a scan that names no spool here changes nothing and says so', async () => {
    stub();
    const onChange = vi.fn();
    render(picker(bound('2'), { canScan: true, onChange }));
    await scan('http://inv/spool/77');
    expect((await screen.findByRole('alert')).textContent).toBe('Spool #77 isn’t in the inventory.');
    await scan('http://inv/filament/m2');
    await waitFor(() => expect(screen.getByRole('alert').textContent).toMatch(/for a filament, not one spool/));
    expect(onChange).not.toHaveBeenCalled();
  });

  it('scanning a filament label on an empty slot lists its spools, and Enter picks the only one', async () => {
    stub();
    const onChange = vi.fn();
    render(picker(baseSlot, { canScan: true, onChange }));
    await scan('http://inv/filament/m2');
    expect(await screen.findByText('#2 ELEGOO Sky Blue PLA PLA')).toBeTruthy();
    await userEvent.keyboard('{Enter}');                       // the search box has the focus
    expect(onChange).toHaveBeenCalledWith(expect.objectContaining({ inventory: { provider: 'p1', spool_ref: '2' } }));
  });

  it.each(['the slot at this position changed (a row above was removed)', 'the spool was cleared meanwhile'])(
    'drops a late scan answer when %s', async why => {
      let answer: (hit: unknown) => void = () => {};
      stubFetch({ 'POST /api/v1/inventory/resolve-label': () => new Promise(r => { answer = r; }) });
      const onChange = vi.fn();
      const { rerender } = render(picker(bound('2'), { canScan: true, onChange }));
      await scan('http://inv/spool/5');
      expect(await screen.findByText('Looking up the code…')).toBeTruthy();
      if (why.startsWith('the slot')) rerender(picker({ ...bound('2'), name: 'Another slot' }, { canScan: true, onChange }));
      else await userEvent.click(screen.getByLabelText('Clear spool selection'));
      expect(screen.queryByText('Looking up the code…')).toBeNull();
      onChange.mockClear();
      await act(async () => { answer({ spool_ref: '5', material_ref: null }); await new Promise(r => setTimeout(r, 20)); });
      expect(onChange).not.toHaveBeenCalled();
    });

  it('a link without its scheme is still a link', async () => {
    const api = stub();
    render(picker(baseSlot, { canScan: true }));
    await paste('192.168.1.5:7912/spool/show/4');
    await waitFor(() => expect(api.to('POST', '/api/v1/inventory/resolve-label')).toHaveLength(1));
  });

  it('offers no scanning, and no link lookup, when the provider cannot decode labels', async () => {
    const api = stub();
    render(picker(baseSlot));
    await userEvent.click(screen.getByPlaceholderText('Search spools…'));
    await userEvent.paste('http://inv/spool/5');
    await new Promise(r => setTimeout(r, 300));
    expect(api.to('POST', '/api/v1/inventory/resolve-label')).toHaveLength(0);
    expect(screen.queryByRole('button', { name: 'Scan a spool label' })).toBeNull();
  });
});
