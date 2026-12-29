import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { FilamentAskEditor } from './FilamentAskEditor';
import userEvent from '@testing-library/user-event';
import { resetPluginStore } from '../api/plugins';
import { decodeQrPhoto } from '../lib/qrDecode';
import { MaterialFill } from './MaterialFill';
import { stubFetch } from '../test/fetchStub';
import { inventoryRoutes, mkMaterial, mkPlugin, mkSpool } from '../test/inventoryFixtures';
import { stubNfc } from '../test/nfcFake';
import { NO_ASK, type FilamentAsk } from '../lib/filamentAsk';

vi.mock('../lib/qrDecode', async orig => ({ ...await orig<typeof import('../lib/qrDecode')>(), decodeQrPhoto: vi.fn() }));

const ask = (over: Partial<FilamentAsk> = {}): FilamentAsk => ({ ...NO_ASK, ...over });

describe('FilamentAskEditor', () => {
  it('choosing a type gives it the subtype "any"; clearing the type clears the subtype', () => {
    const onChange = vi.fn();
    const { rerender } = render(<FilamentAskEditor value={NO_ASK} onChange={onChange} />);
    expect(screen.getByTestId('ask-subtype')).toBeDisabled();
    fireEvent.change(screen.getByTestId('ask-type'), { target: { value: 'PLA' } });
    expect(onChange).toHaveBeenLastCalledWith(ask({ filament_type: 'PLA', filament_subtype: 'any' }));

    rerender(<FilamentAskEditor value={ask({ filament_type: 'PLA', filament_subtype: 'silk' })} onChange={onChange} />);
    fireEvent.change(screen.getByTestId('ask-type'), { target: { value: '' } });
    expect(onChange).toHaveBeenLastCalledWith(ask());
  });

  it('keeps the subtype wildcard and plain filament as distinct choices', () => {
    const onChange = vi.fn();
    render(<FilamentAskEditor value={ask({ filament_type: 'PETG', filament_subtype: 'any' })} onChange={onChange} />);
    const sub = screen.getByTestId<HTMLSelectElement>('ask-subtype');
    expect([...sub.options].map(o => o.value)).toEqual(expect.arrayContaining(['any', 'standard', 'silk']));
    fireEvent.change(sub, { target: { value: 'standard' } });
    expect(onChange).toHaveBeenLastCalledWith(ask({ filament_type: 'PETG', filament_subtype: 'standard' }));
  });

  it('offers matte and metal as subtypes', () => {
    const onChange = vi.fn();
    render(<FilamentAskEditor value={ask({ filament_type: 'PLA', filament_subtype: 'any' })} onChange={onChange} />);
    const sub = screen.getByTestId<HTMLSelectElement>('ask-subtype');
    expect([...sub.options].map(o => o.value)).toEqual(expect.arrayContaining(['matte', 'metal']));
    fireEvent.change(sub, { target: { value: 'metal' } });
    expect(onChange).toHaveBeenLastCalledWith(ask({ filament_type: 'PLA', filament_subtype: 'metal' }));
  });

  it('types a manufacturer by hand and blank means any maker', () => {
    const onChange = vi.fn();
    render(<FilamentAskEditor value={NO_ASK} onChange={onChange} />);
    fireEvent.change(screen.getByTestId('ask-manufacturer'), { target: { value: 'Acme' } });
    expect(onChange).toHaveBeenLastCalledWith(ask({ filament_manufacturer: 'Acme' }));
    fireEvent.change(screen.getByTestId('ask-manufacturer'), { target: { value: '  ' } });
    expect(onChange).toHaveBeenLastCalledWith(NO_ASK);
  });

  it('takes a color name typed into the one color field, and picks or clears a color', () => {
    const onChange = vi.fn();
    const { rerender } = render(<FilamentAskEditor value={NO_ASK} onChange={onChange} />);
    fireEvent.change(screen.getByLabelText('Filament color'), { target: { value: 'white' } });
    expect(onChange).toHaveBeenLastCalledWith(ask({ filament_color: 'white' }));
    fireEvent.change(screen.getByTestId('ask-color-swatch'), { target: { value: '#1a73e8' } });
    expect(onChange).toHaveBeenLastCalledWith(ask({ filament_color: '#1a73e8' }));
    rerender(<FilamentAskEditor value={ask({ filament_color: '#ff0000' })} onChange={onChange} />);
    fireEvent.click(screen.getByLabelText('Any color'));
    expect(onChange).toHaveBeenLastCalledWith(NO_ASK);
  });

  it('selects the whole color on focus, so typing replaces it', () => {
    render(<FilamentAskEditor value={ask({ filament_color: '#E2DEDB' })} onChange={vi.fn()} />);
    const input = screen.getByTestId<HTMLInputElement>('ask-color');
    fireEvent.focus(input);
    expect([input.selectionStart, input.selectionEnd]).toEqual([0, 7]);
  });

  it('shows a multi-color as text with a swatch that is not a picker', () => {
    render(<FilamentAskEditor value={ask({ filament_color: '#FF0000,#0000FF' })} onChange={vi.fn()} />);
    expect(screen.getByTestId<HTMLInputElement>('ask-color').value).toBe('#FF0000,#0000FF');
    expect(screen.queryByLabelText('Pick filament color')).toBeNull();
  });

  it('fills all four parts from an inventory material and keeps no reference to it', () => {
    const onChange = vi.fn();
    const materials = [mkMaterial({ ref: '5', name: 'Silk Red', material: 'PLA', subtype: 'silk', vendor: 'Acme', color_hex: '#FF0000' })];
    render(<FilamentAskEditor value={NO_ASK} onChange={onChange} materials={materials} catalogEnabled />);
    fireEvent.click(screen.getByTestId('ask-pick'));
    fireEvent.change(screen.getByTestId('ask-material'), { target: { value: '5' } });
    expect(onChange).toHaveBeenCalledWith(ask({ filament_manufacturer: 'Acme', filament_type: 'PLA', filament_subtype: 'silk', filament_color: '#FF0000' }));
  });

  it('offers no catalog without an inventory (the tuple is still fully editable)', () => {
    render(<FilamentAskEditor value={NO_ASK} onChange={() => {}} materials={[]} catalogEnabled={false} />);
    expect(screen.queryByTestId('ask-pick')).toBeNull();
    expect(screen.getByTestId('ask-type')).toBeEnabled();
  });
});

describe('FilamentAskEditor typing', () => {
  it('keeps the space while a multi-word manufacturer is typed ("Bambu Lab")', () => {
    const onChange = vi.fn();
    const { rerender } = render(<FilamentAskEditor value={NO_ASK} onChange={onChange} />);
    for (const text of ['Bambu', 'Bambu ', 'Bambu Lab']) {
      fireEvent.change(screen.getByTestId('ask-manufacturer'), { target: { value: text } });
      expect(onChange).toHaveBeenLastCalledWith({ ...NO_ASK, filament_manufacturer: text });
      rerender(<FilamentAskEditor value={{ ...NO_ASK, filament_manufacturer: text }} onChange={onChange} />);
      expect(screen.getByTestId('ask-manufacturer')).toHaveValue(text);
    }
  });
});

describe('FilamentAskEditor by link', () => {
  beforeEach(resetPluginStore);                               // an earlier test may have cached a failed load
  afterEach(() => { vi.unstubAllGlobals(); resetPluginStore(); });
  const silk = mkMaterial({ ref: '5', name: 'Silk Red', material: 'PLA', subtype: 'silk', vendor: 'Acme', color_hex: '#FF0000' });
  const filled = ask({ filament_manufacturer: 'Acme', filament_type: 'PLA', filament_subtype: 'silk', filament_color: '#FF0000' });
  const hits: Record<string, unknown> = {
    'http://inv/spool/9': { spool_ref: '9', material_ref: null }, 'http://inv/filament/5': { spool_ref: null, material_ref: '5' },
  };
  const open = (capabilities?: string[]) => {
    stubFetch({
      ...inventoryRoutes({ plugin: mkPlugin({ id: 'inv', ...(capabilities ? { capabilities } : {}) }), spools: [mkSpool('9', { material: silk })], materials: [silk] }),
      'POST /api/v1/inventory/resolve-label': (c: { body: unknown }) => hits[(c.body as { text: string }).text] ?? { spool_ref: null, material_ref: null },
      'POST /api/v1/inventory/tags/resolve': { uid: '04A1B2C3', spool_ref: '9' },
    });
    const onChange = vi.fn();
    render(<FilamentAskEditor value={NO_ASK} onChange={onChange} materials={[silk]} catalogEnabled />);
    fireEvent.click(screen.getByTestId('ask-pick'));
    return onChange;
  };

  it.each(['http://inv/filament/5', 'http://inv/spool/9'])('fills the ask from %s', async link => {
    const onChange = open();
    await userEvent.type(await screen.findByLabelText('Spool or filament link'), `${link}{Enter}`);
    await waitFor(() => expect(onChange).toHaveBeenCalledWith(filled));
    expect(screen.queryByTestId('ask-material')).toBeNull();    // the picker closes
  });

  it('fills the ask from the spool whose NFC tag is held to the phone', async () => {
    const nfc = stubNfc();
    const onChange = open(['LABEL_SCAN', 'TAG_LINKS']);
    await userEvent.click(await screen.findByRole('button', { name: "Scan a spool's NFC tag" }));
    await nfc.tap('04:a1:b2:c3');
    await waitFor(() => expect(onChange).toHaveBeenCalledWith(filled));
  });

  it('says so when the link is not one of the inventory, and changes nothing', async () => {
    const onChange = open();
    await userEvent.type(await screen.findByLabelText('Spool or filament link'), 'https://shop.test/pla');
    await userEvent.click(screen.getByRole('button', { name: 'Use' }));
    expect((await screen.findByRole('alert')).textContent).toMatch(/isn’t a spool or filament/);
    expect(onChange).not.toHaveBeenCalled();
  });

  it('fills the ask from a scanned label', async () => {
    vi.mocked(decodeQrPhoto).mockResolvedValue('http://inv/spool/9');
    const onChange = open();
    await userEvent.click(await screen.findByRole('button', { name: 'Scan a spool or filament label' }));
    fireEvent.change(screen.getByLabelText('Photo of the QR code'), { target: { files: [new File(['x'], 'l.png', { type: 'image/png' })] } });
    await waitFor(() => expect(onChange).toHaveBeenCalledWith(filled));
  });

  it('a late answer goes to the form as it is now, and only the latest lookup counts', async () => {
    const answers: ((hit: unknown) => void)[] = [];
    stubFetch({ ...inventoryRoutes({ plugin: mkPlugin({ id: 'inv' }), materials: [silk] }),
      'POST /api/v1/inventory/resolve-label': () => new Promise(r => { answers.push(r); }) });
    const blue = mkMaterial({ ref: '6', name: 'Blue' });
    const before = vi.fn(); const now = vi.fn();
    const ui = (onPick: (m: unknown) => void) => <MaterialFill id="x" materials={[silk, blue]} onPick={onPick} />;
    const { rerender } = render(ui(before));
    const field = await screen.findByLabelText('Spool or filament link');
    await userEvent.type(field, 'a{Enter}');
    await userEvent.type(field, 'b{Enter}');
    await waitFor(() => expect(answers).toHaveLength(2));
    rerender(ui(now));                                           // the form was edited while the lookups ran
    answers[1]!({ spool_ref: null, material_ref: '6' });
    await waitFor(() => expect(now).toHaveBeenCalledWith(blue));
    await act(async () => { answers[0]!({ spool_ref: null, material_ref: '5' }); await new Promise(r => setTimeout(r, 20)); });
    expect(now).toHaveBeenCalledTimes(1);
    expect(before).not.toHaveBeenCalled();
  });

  it('offers no link field when the provider cannot decode labels', async () => {
    open(['TRACKS_WEIGHT']);
    await waitFor(() => expect(screen.getByTestId('ask-material')).toBeTruthy());
    expect(screen.queryByLabelText('Spool or filament link')).toBeNull();
  });
});
