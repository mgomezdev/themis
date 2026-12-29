import { useEffect, useRef, useState } from 'react';
import { apiFetch } from '../api/client';
import { saveFileThumbnail } from '../api/files';
import type { FileId } from '../api/ids';
import type { StlScene } from './stlScene';

const inWords = (e: unknown) => (e instanceof Error ? e.message : String(e));

/** A model you can rotate and zoom, and whose current view can be saved as the file's thumbnail. Fills its container's width, square. */
export function StlViewer({ fileId, name, onThumbnailSaved }: { fileId: FileId; name: string; onThumbnailSaved?: () => void }) {
  const host = useRef<HTMLDivElement>(null);
  const scene = useRef<StlScene | null>(null);
  const [saving, setSaving] = useState<'idle' | 'saving' | 'saved' | { error: string }>('idle');
  const [state, setState] = useState<'loading' | 'ready' | { error: string }>('loading');

  useEffect(() => {
    let alive = true;
    const abort = new AbortController();
    setState('loading');
    setSaving('idle');
    (async () => {
      const [{ mountStlScene }, response] = await Promise.all([
        import('./stlScene'),
        apiFetch(`/api/v1/files/${fileId}/download`, { signal: abort.signal }),
      ]);
      if (!response.ok) throw new Error(`download failed (${response.status})`);
      const data = await response.arrayBuffer();
      if (!alive || !host.current) return;
      scene.current = mountStlScene(host.current, data);
      setState('ready');
    })().catch(e => { if (alive) setState({ error: inWords(e) }); });
    return () => { alive = false; abort.abort(); scene.current?.dispose(); scene.current = null; };
  }, [fileId]);

  const saveView = async () => {
    const shown = scene.current;
    if (!shown) return;
    const stillShown = () => scene.current === shown;
    setSaving('saving');
    try {
      await saveFileThumbnail(fileId, await shown.snapshot());
      if (stillShown()) setSaving('saved');
      onThumbnailSaved?.();
    } catch (e) {
      if (stillShown()) setSaving({ error: inWords(e) });
    }
  };

  return (
    <div className="stl-viewer" role="group" aria-label={`3D preview of ${name}`}>
      <div ref={host} className="stl-viewer-canvas" />
      {state === 'loading' && <span className="stl-viewer-note tiny muted" role="status">Loading model…</span>}
      {typeof state === 'object' && <span className="stl-viewer-note tiny text-err" role="alert">No preview: {state.error}</span>}
      {state === 'ready' && (
        <div className="stl-viewer-foot row between wrap gap-2">
          <span className="tiny muted">Drag to rotate · pinch or scroll to zoom</span>
          <button className="btn ghost sm" disabled={saving === 'saving'} onClick={() => void saveView()}>
            {saving === 'saving' ? 'Saving…' : 'Use view as thumbnail'}
          </button>
          {saving === 'saved' && <span className="tiny muted" role="status">Thumbnail saved</span>}
          {typeof saving === 'object' && <span className="tiny text-err" role="alert">Thumbnail not saved: {saving.error}</span>}
        </div>
      )}
    </div>
  );
}
