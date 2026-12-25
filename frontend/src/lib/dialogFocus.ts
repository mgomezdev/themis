import { useEffect, useRef } from 'react';

const FOCUSABLE = 'button:not([disabled]), a[href], video, input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

/** Keyboard focus of a modal dialog: put `ref` and `onKeyDown` on its body. Focus moves in when it opens (unless a field in it
 *  took it), Tab stays inside, and on close focus goes back to where it was. */
export function useDialogFocus<T extends HTMLElement>() {
  const ref = useRef<T>(null);
  // Read while rendering: an `autoFocus` field in the dialog has the focus by the time the effect runs.
  const before = useRef(document.activeElement instanceof HTMLElement ? document.activeElement : null);
  useEffect(() => {
    const back = before.current;
    if (!ref.current?.contains(document.activeElement)) ref.current?.querySelector<HTMLElement>(FOCUSABLE)?.focus();
    return () => { back?.focus(); };
  }, []);
  const onKeyDown = (e: React.KeyboardEvent) => {
    if (e.key !== 'Tab' || !ref.current) return;
    const all = [...ref.current.querySelectorAll<HTMLElement>(FOCUSABLE)];
    if (!all.length) return;
    const first = all[0]!, last = all[all.length - 1]!;
    if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
  };
  return { ref, onKeyDown };
}
