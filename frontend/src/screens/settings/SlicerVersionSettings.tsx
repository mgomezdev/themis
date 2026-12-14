// Settings → Print defaults: slicer version pins (BIZ-416). A printer pinned to a release (its edit form) keeps slicing
// with it when the default is upgraded; this lists the pins and flags the ones behind the default or no longer installed.
import { useEffect, useState } from 'react';
import { getSlicerVersions, type SlicerVersions } from '../../api/slicerVersions';
import { FieldRow } from '../../components/settingsUi';

export function SlicerVersionSettings() {
  const [data, setData] = useState<SlicerVersions | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    getSlicerVersions()
      .then(v => setData({ providers: v.providers ?? [], pinned: v.pinned ?? [] }))   // tolerate an older server's partial body
      .catch(e => setError(e instanceof Error ? e.message : String(e)));
  }, []);
  if (error) return <FieldRow label="Slicer versions"><span className="tiny muted">Couldn&apos;t read slicer versions: {error}</span></FieldRow>;
  if (data === null) return null;
  const supported = data.providers.filter(p => p.supported);
  if (supported.length === 0 && data.pinned.length === 0) return null;
  const behind = data.pinned.filter(p => p.behind).length;

  return (
    <FieldRow label="Slicer versions"
              hint="Pin a printer to a slicer release on its edit form (Fleet) to keep its prints identical when the default is upgraded. Pinned printers' saved slices stay current.">
      <div className="col gap-2" data-testid="slicer-versions">
        {supported.map(p => (
          <div key={p.provider_id} className="small">
            <strong>{p.provider_id}</strong>{' '}
            {p.error ? <span className="muted">— couldn&apos;t reach it ({p.error})</span>
              : <span className="muted">default {p.default ?? 'unknown'} · installed {p.versions.join(', ') || 'none'}</span>}
          </div>
        ))}
        {data.pinned.length === 0 ? <span className="tiny muted">No printer is pinned; all slice with the default.</span> : (
          <>
            {behind > 0 && (
              <div className="small" style={{ color: 'var(--warn)' }}>
                {behind} pinned printer{behind === 1 ? ' is' : 's are'} behind the default.
              </div>
            )}
            <ul className="col gap-1" style={{ margin: 0, paddingLeft: 18 }}>
              {data.pinned.map(p => (
                <li key={p.printer_id} className="small" data-testid={`pinned-${p.printer_id}`}>
                  {p.printer_name}: {p.pinned_version}
                  {p.behind && <span style={{ color: 'var(--warn)' }}> — behind the default ({p.default_version})</span>}
                  {p.installed === false && <span style={{ color: 'var(--err)' }}> — not installed; its slices will fail</span>}
                </li>
              ))}
            </ul>
          </>
        )}
      </div>
    </FieldRow>
  );
}
