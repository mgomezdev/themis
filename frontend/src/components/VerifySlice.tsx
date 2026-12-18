import type { VerifyResult } from '../lib/verifySlice';

export function VerifySliceResult({ result, radius }: { result: VerifyResult; radius: number }) {
  return (
    <div className={`tint tone-${result.ok ? 'ok' : 'err'}`} style={{ padding: '10px 12px', borderRadius: radius }}>
      <div className="tiny tone-text" style={{ fontWeight: 600, marginBottom: result.error ? 4 : 0 }}>
        {result.ok ? '✓ Sliced OK' : '✗ Slice failed'}
      </div>
      {result.error && (
        <div className="mono tiny" style={{
          color: 'var(--text-1)', whiteSpace: 'pre-wrap',
          wordBreak: 'break-all', maxHeight: 160, overflowY: 'auto',
        }}>
          {result.error}
        </div>
      )}
    </div>
  );
}
