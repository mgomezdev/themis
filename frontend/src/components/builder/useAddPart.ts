import { useRef, useState } from 'react';
import { getPartContents, type PartContents } from '../../api/parts';
import type { PartId } from '../../api/ids';
import { addedMessage, canChoose, mustChoose, picksFor, type PartPick } from '../../lib/partLibrary';

export interface AddPartRequest {
  partId: PartId;
  quantity: number;
  /** Ask for the file wherever there are several, not only where there is no default. */
  ask?: boolean;
  /** The "no file yet" row of the project this stands in for: nothing is added while there still is no file. */
  replaces?: string;
}

/** Bring a library part into the draft: fetch what it means, ask for files only where needed, then hand over the picks. */
export function useAddPart(onAdd: (picks: PartPick[], request: AddPartRequest) => void) {
  const [pending, setPending] = useState<{ contents: PartContents; request: AddPartRequest } | null>(null);
  const [message, setMessage] = useState<{ text: string; error: boolean } | null>(null);
  const [busy, setBusy] = useState(false);
  const latest = useRef(0);

  function add(contents: PartContents, picks: PartPick[], request: AddPartRequest) {
    setPending(null);
    if (request.replaces && picks.every(p => p.fileId === null)) {
      setMessage({ text: `${contents.name} still has no file. Link one in the part library, then try again.`, error: false });
      return;
    }
    onAdd(picks, request);
    setMessage({ text: addedMessage(contents.name, picks, request.quantity), error: false });
  }

  async function start(request: AddPartRequest) {
    const mine = ++latest.current;
    setBusy(true);
    setMessage(null);
    try {
      const contents = await getPartContents(request.partId);
      if (mine !== latest.current) return;
      if (contents.lines.some(mustChoose) || (request.ask && contents.lines.some(canChoose))) setPending({ contents, request });
      else add(contents, picksFor(contents.lines, new Map()), request);
    } catch (e) {
      if (mine === latest.current) setMessage({ text: `Could not add the part: ${e instanceof Error ? e.message : String(e)}`, error: true });
    } finally {
      if (mine === latest.current) setBusy(false);
    }
  }

  return {
    start, busy, message,
    pending: pending?.contents ?? null,
    pick: (picks: PartPick[]) => { if (pending) add(pending.contents, picks, pending.request); },
    cancel: () => setPending(null),
    dismiss: () => setMessage(null),
  };
}
