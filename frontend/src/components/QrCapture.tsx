import { useRef, useState } from 'react';
import { decodeQrPhoto } from '../lib/qrDecode';
import { Icons } from './icons';
import { liveCameraSupported, useQrScanner } from './useQrScanner';

/** Reads a QR code: live from the camera where the browser allows it (https), and from a photo everywhere. */
export function QrCapture({ onCode }: { onCode: (text: string) => void }) {
  const live = liveCameraSupported();
  const { videoRef, error: cameraError } = useQrScanner(live, onCode);
  const fileRef = useRef<HTMLInputElement>(null);
  const [reading, setReading] = useState(false);
  const [photoError, setPhotoError] = useState('');

  async function readPhoto(file: File) {
    setReading(true); setPhotoError('');
    try {
      const text = await decodeQrPhoto(file);
      if (text) onCode(text);
      else setPhotoError('No QR code found in that photo. Move closer, keep it sharp and try again.');
    } catch { setPhotoError('That picture could not be read.'); }
    finally { setReading(false); }
  }

  const error = photoError || cameraError;
  return (
    <div className="col gap-2">
      {live && !cameraError && <video ref={videoRef} className="qr-video" muted playsInline aria-label="Camera preview" />}
      {!live && <div className="small muted">Live scanning needs https. On this address, take a photo of the code instead.</div>}
      <button type="button" className="btn" disabled={reading} onClick={() => fileRef.current?.click()}>
        {Icons.camera} {reading ? 'Reading photo…' : 'Take or choose a photo'}
      </button>
      <input ref={fileRef} type="file" accept="image/*" capture="environment" hidden aria-label="Photo of the QR code"
             onChange={e => { const f = e.target.files?.[0]; e.target.value = ''; if (f) void readPhoto(f); }} />
      {error && <div role="alert" className="notice warn">{error}</div>}
    </div>
  );
}
