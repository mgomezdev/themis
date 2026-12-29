import { useEffect, useRef, useState } from 'react';
import { createPortal, flushSync } from 'react-dom';
import {
  CAP, fetchSpools, linkTag, resolveTag, spoolDetail, spoolMatches, spoolRowLabel, useInventory, type InvSpool,
} from '../api/inventory';
import { useDialogFocus } from '../lib/dialogFocus';
import { Icons } from './icons';
import { Swatch } from './ui';
import { tagScanSupported, useTagReader } from './useTagReader';

const message = (e: unknown) => (e instanceof Error ? e.message : String(e));

/** Waits for a tag. A linked one answers with its spool; a new one is first linked to a spool chosen here. */
function ScanTagDialog({ onSpool, onClose }: { onSpool: (spool: InvSpool) => void; onClose: () => void }) {
  const body = useDialogFocus<HTMLDivElement>();
  const [looking, setLooking] = useState(false);
  const [problem, setProblem] = useState('');
  const [unknown, setUnknown] = useState<{ uid: string; spools: InvSpool[] } | null>(null);
  const [query, setQuery] = useState('');
  const [chosen, setChosen] = useState<InvSpool | null>(null);
  const [linking, setLinking] = useState(false);
  const current = useRef('');                 // the tag being handled: the phone keeps reporting one that is held to it
  const busy = useRef(false);                 // a link is being saved: another tag must not change what is on screen
  const open = useRef(true);
  const pick = useRef(onSpool);               // the newest one: what it applies to can change during a lookup
  pick.current = onSpool;
  useEffect(() => { open.current = true; return () => { open.current = false; }; }, []);

  async function onTag(uid: string) {
    if (busy.current || uid === current.current) return;
    current.current = uid;
    const latest = () => open.current && current.current === uid;
    setLooking(true); setProblem(''); setUnknown(null); setChosen(null); setQuery('');
    try {
      const [hit, spools] = await Promise.all([resolveTag(uid), fetchSpools()]);
      if (!latest()) return;
      const spool = spools.find(s => s.ref === hit.spool_ref);
      if (spool) { pick.current(spool); return; }
      if (hit.spool_ref == null) setUnknown({ uid: hit.uid, spools });
      else {                                  // the list can be an older copy: don't offer to move a good link
        current.current = '';
        setProblem(`This tag is on spool #${hit.spool_ref}, which isn’t in the list yet. Hold it to the phone again in a moment.`);
      }
    } catch (e) {
      if (!latest()) return;
      current.current = '';                   // holding the same tag again retries
      setProblem(`Could not look the tag up: ${message(e)}. Hold it to the phone again.`);
    }
    setLooking(false);
  }
  const { error } = useTagReader(uid => void onTag(uid));

  async function link() {
    if (!unknown || !chosen || busy.current) return;
    busy.current = true;
    setLinking(true); setProblem('');
    try {
      await linkTag(chosen.ref, unknown.uid);
      if (open.current) pick.current(chosen);
    } catch (e) { if (open.current) setProblem(`Could not link the tag: ${message(e)}`); }
    finally { busy.current = false; if (open.current) setLinking(false); }
  }

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose(); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose]);

  const shown = unknown?.spools.filter(s => spoolMatches(s, query)) ?? [];
  // In a portal, like ScanCodeButton's dialog: React still bubbles events to the picker, hence stopPropagation.
  return createPortal(
    <div className="rec-modal over" onClick={e => { e.stopPropagation(); onClose(); }}>
      <div className="card qr-dialog" role="dialog" aria-modal="true" aria-label="Scan an NFC tag" ref={body.ref}
           onKeyDown={body.onKeyDown} onClick={e => e.stopPropagation()}>
        <div className="row between">
          <div className="fw-600">Scan an NFC tag</div>
          <button type="button" className="btn ghost icon sm" aria-label="Close" onClick={onClose}>{Icons.x}</button>
        </div>
        {(problem || error) && <div role="alert" className="notice warn">{problem || error}</div>}
        <div role="status" className={unknown ? 'small' : 'small muted'}>
          {unknown ? `Tag ${unknown.uid} isn’t linked to a spool yet. Which spool is it on?`
            : looking ? 'Looking up the tag…' : 'Hold the back of the phone to the tag on the spool.'}
        </div>
        {unknown && (
          <>
            <input className="input" aria-label="Search spools" placeholder="Search spools…" value={query} disabled={linking}
                   onChange={e => { setQuery(e.target.value); setChosen(null); }} />
            <div className="tag-spools">
              {shown.length === 0 && <div className="picker-note">No spools match</div>}
              {shown.map(s => (
                <button key={s.ref} type="button" className="tag-spool" aria-pressed={chosen?.ref === s.ref} disabled={linking} onClick={() => setChosen(s)}>
                  <Swatch color={s.material?.color_hex} />
                  <span className="grow">{spoolRowLabel(s)}</span>
                  <span className="small muted">{spoolDetail(s)}</span>
                </button>
              ))}
            </div>
            <button type="button" className="btn primary" disabled={!chosen} aria-disabled={linking} onClick={() => void link()}>
              {linking ? 'Linking…' : chosen ? `Link tag to #${chosen.ref} and use it` : 'Choose a spool'}
            </button>
          </>
        )}
      </div>
    </div>,
    document.body,
  );
}

interface ScanTagButtonProps {
  onSpool: (spool: InvSpool) => void;
  label: string;
  /** Show the label as text, not only an icon. */
  showLabel?: boolean;
}

/** Picks a spool by its NFC tag. Renders nothing where the browser can't read tags or the inventory can't link them. */
export function ScanTagButton(props: ScanTagButtonProps) {
  return tagScanSupported() ? <SupportedScanTagButton {...props} /> : null;
}

function SupportedScanTagButton({ onSpool, label, showLabel = false }: ScanTagButtonProps) {
  const canLink = useInventory().has(CAP.TAG_LINKS);
  const [open, setOpen] = useState(false);
  if (!canLink) return null;
  function found(spool: InvSpool) {
    flushSync(() => setOpen(false));       // closing hands the focus back; do it first, so the caller may move it
    onSpool(spool);
  }
  return (
    <>
      <button type="button" className={showLabel ? 'btn' : 'btn icon'} title={label} aria-label={label} onClick={() => setOpen(true)}>
        {Icons.nfc}{showLabel && <> {label}</>}
      </button>
      {open && <ScanTagDialog onClose={() => setOpen(false)} onSpool={found} />}
    </>
  );
}
