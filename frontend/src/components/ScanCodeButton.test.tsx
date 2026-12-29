import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ScanCodeButton } from './ScanCodeButton';
import { QrReaderUnavailable, decodeQrPhoto } from '../lib/qrDecode';

vi.mock('../lib/qrDecode', async orig => ({ ...await orig<typeof import('../lib/qrDecode')>(), decodeQrPhoto: vi.fn() }));
const decode = vi.mocked(decodeQrPhoto);
const png = new File(['x'], 'label.png', { type: 'image/png' });

const open = async () => {
  const onCode = vi.fn(); const outside = vi.fn();
  render(<div onClick={outside}><ScanCodeButton label="Scan it" onCode={onCode} /></div>);
  await userEvent.click(screen.getByRole('button', { name: 'Scan it' }));
  outside.mockClear();
  return { onCode, outside };
};

describe('ScanCodeButton', () => {
  afterEach(() => { vi.unstubAllGlobals(); decode.mockReset(); });

  it('on plain http (no camera access) says why, and reads the code from a photo', async () => {
    decode.mockResolvedValue('s-12');
    const { onCode } = await open();
    expect(screen.getByText(/Live scanning needs https/)).toBeTruthy();
    expect(screen.queryByLabelText('Camera preview')).toBeNull();
    fireEvent.change(screen.getByLabelText('Photo of the QR code'), { target: { files: [png] } });
    await waitFor(() => expect(onCode).toHaveBeenCalledWith('s-12'));
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('stays open with a hint when the photo has no code, and when it is not a picture', async () => {
    const { onCode } = await open();
    decode.mockResolvedValueOnce(null);
    fireEvent.change(screen.getByLabelText('Photo of the QR code'), { target: { files: [png] } });
    expect((await screen.findByRole('alert')).textContent).toMatch(/No QR code found/);
    decode.mockRejectedValueOnce(new Error('bad'));
    fireEvent.change(screen.getByLabelText('Photo of the QR code'), { target: { files: [png] } });
    await waitFor(() => expect(screen.getByRole('alert').textContent).toMatch(/could not be read/));
    expect(onCode).not.toHaveBeenCalled();
  });

  it('a photo still being read when the scanner is closed reports nothing', async () => {
    let done: (text: string) => void = () => {};
    decode.mockReturnValue(new Promise(r => { done = r; }));
    const { onCode } = await open();
    fireEvent.change(screen.getByLabelText('Photo of the QR code'), { target: { files: [png] } });
    await userEvent.click(screen.getByRole('button', { name: 'Close' }));
    await act(async () => { done('s-12'); await Promise.resolve(); });
    expect(onCode).not.toHaveBeenCalled();
  });

  it('tells a missing QR reader from an unreadable picture', async () => {
    await open();
    decode.mockRejectedValue(new QrReaderUnavailable('x'));
    fireEvent.change(screen.getByLabelText('Photo of the QR code'), { target: { files: [png] } });
    expect((await screen.findByRole('alert')).textContent).toMatch(/reader could not be loaded/);
  });

  it('closes on Escape and on the backdrop, without the click reaching what is behind it', async () => {
    const { outside } = await open();
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(screen.queryByRole('dialog')).toBeNull();
    await userEvent.click(screen.getByRole('button', { name: 'Scan it' }));
    outside.mockClear();
    fireEvent.click(screen.getByRole('dialog').parentElement!);
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(outside).not.toHaveBeenCalled();
  });
});
