import { useEffect, useState } from 'react';
import { resolveLabel, type LabelHit } from '../api/inventory';

/** A link or label code ("https://…", "192.168.1.5:7912/…", "scheme:s-12") rather than words to search for. Which ones mean something is the provider's call. */
export const looksLikeCode = (text: string): boolean => /^([\w.+-]+:\S+|[^\s/]+\/[^\s/]+\/\S+)$/.test(text.trim());

/** What to say when a code did not lead to a spool or material that can be picked. */
export function codeProblem(hit: LabelHit): string {
  if (hit.spool_ref != null) return `Spool #${hit.spool_ref} isn’t in the inventory.`;
  if (hit.material_ref != null) return `Filament #${hit.material_ref} isn’t in the inventory.`;
  return 'That isn’t a spool or filament of the active inventory.';
}

export const LOOKUP_FAILED = 'Could not look that code up. Check the connection and enter it again.';

export type LabelLookup = { status: 'idle' | 'pending' | 'failed' } | { status: 'done'; hit: LabelHit };

/** Resolves `text` through the inventory provider while it looks like a code (after a short pause in typing). */
export function useLabelCode(text: string): LabelLookup {
  const code = looksLikeCode(text) ? text.trim() : '';
  const [answer, setAnswer] = useState<{ code: string; hit: LabelHit | null } | null>(null);
  useEffect(() => {
    if (!code) return;
    let alive = true;
    const timer = setTimeout(() => {
      resolveLabel(code)
        .then(hit => { if (alive) setAnswer({ code, hit }); })
        .catch(() => { if (alive) setAnswer({ code, hit: null }); });
    }, 200);
    return () => { alive = false; clearTimeout(timer); };
  }, [code]);
  if (!code) return { status: 'idle' };
  if (answer?.code !== code) return { status: 'pending' };
  return answer.hit ? { status: 'done', hit: answer.hit } : { status: 'failed' };
}
