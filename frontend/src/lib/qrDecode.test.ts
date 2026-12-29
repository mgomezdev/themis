import { afterEach, describe, expect, it, vi } from 'vitest';
import { createFrameDecoder, decodeQrPhoto } from './qrDecode';
import { QR_TEXT, stubCanvas } from '../test/qrFixture';

const photo = (width: number, height = width) => {
  const close = vi.fn();
  vi.stubGlobal('createImageBitmap', vi.fn().mockResolvedValue({ width, height, close }));
  return close;
};
const detector = (rawValue: string | null, formats = ['qr_code']) => {
  const detect = vi.fn().mockResolvedValue(rawValue ? [{ rawValue }] : []);
  window.BarcodeDetector = class { static getSupportedFormats = () => Promise.resolve(formats); detect = detect; };
  return detect;
};
const video = (videoWidth: number) => ({ videoWidth, videoHeight: videoWidth }) as HTMLVideoElement;

afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); delete window.BarcodeDetector; });

describe('decodeQrPhoto', () => {
  it('reads a real code without a built-in detector, and frees the picture', async () => {
    const close = photo(300);
    stubCanvas();
    expect(await decodeQrPhoto(new Blob())).toBe(QR_TEXT);
    expect(close).toHaveBeenCalled();
  });

  it('looks again at more detail before it gives up on a large photo, never above its real size', async () => {
    photo(2000, 1000);
    const sizes = stubCanvas({ blank: true });
    expect(await decodeQrPhoto(new Blob())).toBeNull();
    expect(sizes).toEqual([[800, 400], [1600, 800], [2000, 1000]]);
  });

  it('still decodes when the built-in detector finds nothing', async () => {
    photo(300); stubCanvas();
    const detect = detector(null);
    expect(await decodeQrPhoto(new Blob())).toBe(QR_TEXT);
    expect(detect).toHaveBeenCalled();
  });
});

describe('createFrameDecoder', () => {
  it('uses the built-in detector when it reads QR codes', async () => {
    detector('native');
    expect(await (await createFrameDecoder())(video(640))).toBe('native');
  });

  it('decodes by itself when there is no detector, or one that cannot read QR codes', async () => {
    stubCanvas();
    expect(await (await createFrameDecoder())(video(300))).toBe(QR_TEXT);
    detector('native', ['ean_13']);
    expect(await (await createFrameDecoder())(video(300))).toBe(QR_TEXT);
  });

  it('has nothing to read before the camera delivers a frame', async () => {
    stubCanvas();
    expect(await (await createFrameDecoder())(video(0))).toBeNull();
  });
});
