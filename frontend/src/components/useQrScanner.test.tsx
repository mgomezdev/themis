import { render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { liveCameraSupported, useQrScanner } from './useQrScanner';
import * as qrDecode from '../lib/qrDecode';
import { QR_TEXT, stubCanvas } from '../test/qrFixture';

function Probe({ active, onCode }: { active: boolean; onCode: (t: string) => void }) {
  const { videoRef, error } = useQrScanner(active, onCode);
  return <div><video ref={videoRef} data-testid="video" />{error && <span role="alert">{error}</span>}</div>;
}

vi.mock('../lib/qrDecode', { spy: true });

const track = () => ({ stop: vi.fn() });

function stubCamera(codes: string[][]) {
  const t = track();
  const getUserMedia = vi.fn().mockResolvedValue({ getTracks: () => [t] });
  vi.stubGlobal('navigator', { mediaDevices: { getUserMedia } });
  const frames = [...codes];
  window.BarcodeDetector = class { detect = vi.fn(() => Promise.resolve((frames.shift() ?? []).map(rawValue => ({ rawValue })))); };
  HTMLMediaElement.prototype.play = vi.fn().mockResolvedValue(undefined);
  return { t, getUserMedia };
}

describe('useQrScanner', () => {
  afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); delete window.BarcodeDetector; });

  it('knows whether the page may open the camera', () => {
    expect(liveCameraSupported()).toBe(false);            // plain http: browsers hide mediaDevices
    stubCamera([]);
    expect(liveCameraSupported()).toBe(true);
  });

  it('scans without a built-in detector (iPhone, Firefox)', async () => {
    stubCamera([]);
    delete window.BarcodeDetector;
    stubCanvas();
    vi.spyOn(HTMLVideoElement.prototype, 'videoWidth', 'get').mockReturnValue(300);
    vi.spyOn(HTMLVideoElement.prototype, 'videoHeight', 'get').mockReturnValue(300);
    const onCode = vi.fn();
    render(<Probe active onCode={onCode} />);
    await waitFor(() => expect(onCode).toHaveBeenCalledWith(QR_TEXT), { timeout: 3000 });
  });

  it('reports each distinct code once, and releases the camera when deactivated', async () => {
    const { t, getUserMedia } = stubCamera([['a'], ['a'], ['b'], []]);
    const onCode = vi.fn<(text: string) => void>();
    const { rerender } = render(<Probe active onCode={onCode} />);

    await waitFor(() => expect(onCode).toHaveBeenCalledTimes(2), { timeout: 2000 });
    expect(onCode.mock.calls.map(c => c[0])).toEqual(['a', 'b']);
    expect(getUserMedia).toHaveBeenCalledWith({ video: { facingMode: 'environment' } });

    rerender(<Probe active={false} onCode={onCode} />);
    expect(t.stop).toHaveBeenCalled();
  });

  it('releases the camera when closed before it was granted', async () => {
    const { t, getUserMedia } = stubCamera([]);
    let grant: (s: unknown) => void = () => {};
    getUserMedia.mockReturnValue(new Promise(r => { grant = r; }));
    const { unmount } = render(<Probe active onCode={vi.fn()} />);
    unmount();
    expect(t.stop).not.toHaveBeenCalled();
    grant({ getTracks: () => [t] });
    await waitFor(() => expect(t.stop).toHaveBeenCalled());
  });

  it('turns the camera off again when the QR reader fails to load', async () => {
    const { t } = stubCamera([]);
    vi.spyOn(qrDecode, 'createFrameDecoder').mockRejectedValue(new qrDecode.QrReaderUnavailable('x'));
    render(<Probe active onCode={vi.fn()} />);
    expect((await screen.findByRole('alert')).textContent).toMatch(/reader could not be loaded/);
    expect(t.stop).toHaveBeenCalled();
  });

  it('explains a denied camera permission', async () => {
    const err = Object.assign(new Error('no'), { name: 'NotAllowedError' });
    vi.stubGlobal('navigator', { mediaDevices: { getUserMedia: vi.fn().mockRejectedValue(err) } });
    window.BarcodeDetector = class { detect = vi.fn(); };
    render(<Probe active onCode={vi.fn()} />);

    expect((await screen.findByRole('alert')).textContent).toMatch(/permission was denied/);
  });
});
