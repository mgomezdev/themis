import { useEffect, useRef, useState } from 'react';
import { QrReaderUnavailable, createFrameDecoder } from '../lib/qrDecode';

/** True where the page may open the camera: browsers allow it on https (and localhost) only. */
export const liveCameraSupported = () => typeof navigator !== 'undefined' && !!navigator.mediaDevices?.getUserMedia;

export const READER_UNAVAILABLE = 'The QR reader could not be loaded. Check the connection and reload the page.';

/**
 * Scans QR codes from the rear camera into `videoRef` while `active`; calls `onCode` for each distinct
 * code (the same code isn't repeated until a different one is seen). Camera errors land in `error`.
 */
export function useQrScanner(active: boolean, onCode: (text: string) => void) {
  const videoRef = useRef<HTMLVideoElement>(null);
  const [error, setError] = useState<string | null>(null);
  const onCodeRef = useRef(onCode);
  onCodeRef.current = onCode;

  useEffect(() => {
    if (!active) return;
    let stream: MediaStream | null = null;
    let timer: ReturnType<typeof setInterval> | null = null;
    let cancelled = false;
    let decoding = false;
    let last = '';
    const release = () => stream?.getTracks().forEach(t => t.stop());
    setError(null);

    void (async () => {
      try {
        stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: 'environment' } });
        if (cancelled) { release(); return; }
        const video = videoRef.current;
        if (!video) { release(); return; }
        video.srcObject = stream;
        await video.play().catch(() => {});
        const decode = await createFrameDecoder();
        if (cancelled) return;                       // the cleanup below already stopped the camera
        timer = setInterval(async () => {
          if (decoding) return;                      // a slow frame: don't pile up
          decoding = true;
          try {
            const text = await decode(video);
            if (text && text !== last && !cancelled) { last = text; onCodeRef.current(text); }
          } catch { /* a frame that can't be decoded yet */ }
          finally { decoding = false; }
        }, 300);
      } catch (e) {
        release();                                   // the camera may be on already (the decoder failed to load)
        if (cancelled) return;
        setError(e instanceof QrReaderUnavailable ? READER_UNAVAILABLE : e instanceof Error && e.name === 'NotAllowedError'
          ? 'Camera permission was denied. Allow it in the browser, or take a photo of the code.'
          : 'Could not start the camera. Take a photo of the code instead.');
      }
    })();

    return () => {
      cancelled = true;
      if (timer) clearInterval(timer);
      release();
    };
  }, [active]);

  return { videoRef, error };
}
