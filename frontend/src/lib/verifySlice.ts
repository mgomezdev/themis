import { useState } from 'react';
import { verifySlice } from '../api/queue';
import type { JobId, PrinterId } from '../api/ids';

export type VerifyResult = { ok: boolean; error: string | null };

/** State for a "test slice this job on one printer" control. */
export function useVerifySlice(jobId: JobId | null) {
  const [printerId, setPrinterId] = useState<PrinterId | null>(null);
  const [running, setRunning] = useState(false);
  const [result, setResult] = useState<VerifyResult | null>(null);
  async function run() {
    if (jobId === null || printerId === null) return;
    setRunning(true);
    setResult(null);
    try {
      setResult(await verifySlice(jobId, printerId));
    } catch (e: unknown) {
      setResult({ ok: false, error: e instanceof Error ? e.message : String(e) });
    } finally {
      setRunning(false);
    }
  }
  return { printerId, setPrinterId, running, result, setResult, run };
}
