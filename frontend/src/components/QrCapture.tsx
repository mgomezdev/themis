import { useEffect, useRef, useState } from 'react';
import { QrReaderUnavailable, decodeQrPhoto } from '../lib/qrDecode';
import { Icons } from './icons';
import { READER_UNAVAILABLE, liveCameraSupported, useQrScanner } from './useQrScanner';

/** Reads a QR code: live from the camera where the browser allows it (https), and from a photo everywhere.
 *  `onCode` gets one code, and none once this is closed (a photo can still be decoding then). */
export function QrCapture({ onCode }: { onCode: (text: string) => void }) {
  const live = liveCameraSupported();
  const finished = useRef(false);
  useEffect(() => { finished.current = false; return () => { finished.current = true; }; }, []);
  function report(text: string) {
    if (finished.current) return;
    finished.current = true;
    onCode(text);
  }
  const { videoRef, error: cameraError } = useQrScanner(live, report);
  const fileRef = useRef<HTMLInputElement>(null);
  const [reading, setReading] = useState(false);
  const [photoError, setPhotoError] = useState('');

  async function readPhoto(file: File) {
    setReading(true); setPhotoError('');
    try {
      const text = await decodeQrPhoto(file);
      if (text) report(text);
      else setPhotoError('No QR code found in that photo. Move closer, keep it sharp and try again.');
    } catch (e) { setPhotoError(e instanceof QrReaderUnavailable ? READER_UNAVAILABLE : 'That picture could not be read.'); }
    finally { setReading(false); }
  }

  const error = photoError || cameraError;
  return (
    <div className="col gap-2">
      {live && !cameraError && <video ref={videoRef} className="qr-video" muted playsInline aria-label="Camera preview" />}
      {!live && <div className="small muted">Live scanning needs https. On this address, take a photo of the code instead.</div>}
      <button type="button" className="btn" disabled={reading} onClick={() => fileRef.current?.click()}>
        {Icons.camera} {reading ? 'Reading photo…' : 'Take a photo'}
      </button>
      <input ref={fileRef} type="file" accept="image/*" capture="environment" hidden aria-label="Photo of the QR code"
             onChange={e => { const f = e.target.files?.[0]; e.target.value = ''; if (f) void readPhoto(f); }} />
      {error && <div role="alert" className="notice warn">{error}</div>}
    </div>
  );
}
