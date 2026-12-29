// QR decoding for every browser: the built-in BarcodeDetector where it exists (Chrome on Android), else jsQR, loaded on first use
// (iPhone, iPad, Firefox, and any browser on plain http, where BarcodeDetector is hidden).

interface DetectedCode { rawValue: string }
interface BarcodeDetectorLike { detect(source: CanvasImageSource): Promise<DetectedCode[]> }
interface BarcodeDetectorClass {
  new (opts?: { formats: string[] }): BarcodeDetectorLike;
  getSupportedFormats?: () => Promise<string[]>;
}

declare global {
  interface Window { BarcodeDetector?: BarcodeDetectorClass }
}

/** The text of the QR code in one camera frame, or null. */
export type FrameDecoder = (video: HTMLVideoElement) => Promise<string | null>;

const VIDEO_MAX = 800;
/** Longest side tried for a photo, in turn: small finds a code that fills the picture, large one that is a small part of it. */
const PHOTO_MAX = [800, 1600, 2800];

async function nativeDetector(): Promise<BarcodeDetectorLike | null> {
  const Detector = window.BarcodeDetector;
  if (!Detector) return null;
  try {
    const formats = await Detector.getSupportedFormats?.();
    return formats && !formats.includes('qr_code') ? null : new Detector({ formats: ['qr_code'] });
  } catch { return null; }
}

function pixels(source: CanvasImageSource, width: number, height: number, max: number): ImageData | null {
  if (!width || !height) return null;                    // the camera has no frame yet
  const scale = Math.min(1, max / Math.max(width, height));
  const canvas = document.createElement('canvas');
  canvas.width = Math.max(1, Math.round(width * scale));
  canvas.height = Math.max(1, Math.round(height * scale));
  const ctx = canvas.getContext('2d', { willReadFrequently: true });
  if (!ctx) return null;
  ctx.drawImage(source, 0, 0, canvas.width, canvas.height);
  return ctx.getImageData(0, 0, canvas.width, canvas.height);
}

/** The decoder is a chunk of its own: offline, or after an update of Themis, it can be missing. */
export class QrReaderUnavailable extends Error {}

const loadJsQr = async () => {
  try { return (await import('jsqr')).default; }
  catch { throw new QrReaderUnavailable('the QR reader could not be loaded'); }
};

export async function createFrameDecoder(): Promise<FrameDecoder> {
  const native = await nativeDetector();
  if (native) return async video => (await native.detect(video))[0]?.rawValue || null;
  const jsQR = await loadJsQr();
  return video => {
    const img = pixels(video, video.videoWidth, video.videoHeight, VIDEO_MAX);
    return Promise.resolve((img && jsQR(img.data, img.width, img.height, { inversionAttempts: 'dontInvert' })?.data) || null);
  };
}

/** The text of the QR code in a picture, or null when there is none. Throws when the file is not a picture the browser can read. */
export async function decodeQrPhoto(file: Blob): Promise<string | null> {
  const bitmap = await createImageBitmap(file);
  try {
    const native = await nativeDetector();
    const hit = native && (await native.detect(bitmap).catch(() => []))[0]?.rawValue;
    if (hit) return hit;
    const jsQR = await loadJsQr();
    const longest = Math.max(bitmap.width, bitmap.height);
    for (const [i, max] of PHOTO_MAX.entries()) {
      if (i > 0 && longest <= PHOTO_MAX[i - 1]!) break;     // no more detail to gain
      const img = pixels(bitmap, bitmap.width, bitmap.height, max);
      const text = img && jsQR(img.data, img.width, img.height)?.data;
      if (text) return text;
    }
    return null;
  } finally { bitmap.close(); }
}
