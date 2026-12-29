import { useEffect, useState } from 'react';
import { createPortal, flushSync } from 'react-dom';
import { useDialogFocus } from '../lib/dialogFocus';
import { Icons } from './icons';
import { QrCapture } from './QrCapture';

function ScanCodeDialog({ onCode, onClose }: { onCode: (text: string) => void; onClose: () => void }) {
  const body = useDialogFocus<HTMLDivElement>();
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose(); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose]);
  // In a portal, so a card's overflow or transform can't clip it; React still bubbles events to the picker, hence stopPropagation.
  return createPortal(
    <div className="rec-modal" onClick={e => { e.stopPropagation(); onClose(); }}>
      <div className="card qr-dialog" role="dialog" aria-modal="true" aria-label="Scan a label" ref={body.ref}
           onKeyDown={body.onKeyDown} onClick={e => e.stopPropagation()}>
        <div className="row between">
          <div className="fw-600">Scan a label</div>
          <button type="button" className="btn ghost icon sm" aria-label="Close" onClick={onClose}>{Icons.x}</button>
        </div>
        <QrCapture onCode={onCode} />
      </div>
    </div>,
    document.body,
  );
}

/** Opens the QR scanner; `onCode` gets the text of the first code read, and the scanner closes. */
export function ScanCodeButton({ onCode, label }: { onCode: (text: string) => void; label: string }) {
  const [open, setOpen] = useState(false);
  function scanned(text: string) {
    flushSync(() => setOpen(false));       // closing hands the focus back; do it first, so the caller may move it
    onCode(text);
  }
  return (
    <>
      <button type="button" className="btn icon" title={label} aria-label={label} onClick={() => setOpen(true)}>{Icons.camera}</button>
      {open && <ScanCodeDialog onClose={() => setOpen(false)} onCode={scanned} />}
    </>
  );
}
