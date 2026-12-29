import { useEffect, useRef, useState } from 'react';
import { apiFetch } from '../api/client';
import type { FileId } from '../api/ids';

/** A model you can rotate and zoom. Fills its container's width, square. */
export function StlViewer({ fileId, name }: { fileId: FileId; name: string }) {
  const host = useRef<HTMLDivElement>(null);
  const [state, setState] = useState<'loading' | 'ready' | { error: string }>('loading');

  useEffect(() => {
    let alive = true;
    let dispose: (() => void) | undefined;
    const abort = new AbortController();
    setState('loading');
    (async () => {
      const [{ mountStlScene }, response] = await Promise.all([
        import('./stlScene'),
        apiFetch(`/api/v1/files/${fileId}/download`, { signal: abort.signal }),
      ]);
      if (!response.ok) throw new Error(`download failed (${response.status})`);
      const data = await response.arrayBuffer();
      if (!alive || !host.current) return;
      dispose = mountStlScene(host.current, data);
      setState('ready');
    })().catch(e => { if (alive) setState({ error: e instanceof Error ? e.message : String(e) }); });
    return () => { alive = false; abort.abort(); dispose?.(); };
  }, [fileId]);

  return (
    <div className="stl-viewer" role="group" aria-label={`3D preview of ${name}`}>
      <div ref={host} className="stl-viewer-canvas" />
      {state === 'loading' && <span className="stl-viewer-note tiny muted" role="status">Loading model…</span>}
      {typeof state === 'object' && <span className="stl-viewer-note tiny text-err" role="alert">No preview: {state.error}</span>}
      {state === 'ready' && <span className="stl-viewer-hint tiny muted">Drag to rotate · pinch or scroll to zoom</span>}
    </div>
  );
}
