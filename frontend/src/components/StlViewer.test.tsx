import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import { StlViewer } from './StlViewer';
import { mountStlScene } from './stlScene';
import { asFileId } from '../api/ids';

vi.mock('./stlScene', () => ({ mountStlScene: vi.fn() }));   // jsdom has no WebGL; e2e/stl-viewer.spec.ts draws for real

const dispose = vi.fn();
beforeEach(() => {
  vi.mocked(mountStlScene).mockReset().mockReturnValue(dispose);
  dispose.mockReset();
  vi.stubGlobal('fetch', vi.fn(() => Promise.resolve(new Response(new Uint8Array([1, 2, 3])))));
});

describe('StlViewer', () => {
  it('draws the downloaded file and tears the scene down when closed', async () => {
    const { unmount } = render(<StlViewer fileId={asFileId(7)} name="bin.stl" />);
    await screen.findByText(/drag to rotate/i);
    expect(vi.mocked(fetch).mock.calls[0]![0]).toBe('/api/v1/files/7/download');
    expect(vi.mocked(mountStlScene).mock.calls[0]![1].byteLength).toBe(3);
    expect(dispose).not.toHaveBeenCalled();
    unmount();
    expect(dispose).toHaveBeenCalledOnce();
  });

  it('draws nothing when closed before the download finishes, and cancels it', async () => {
    let finish!: (r: Response) => void;
    vi.stubGlobal('fetch', vi.fn(() => new Promise<Response>(resolve => { finish = resolve; })));
    const { unmount } = render(<StlViewer fileId={asFileId(7)} name="bin.stl" />);
    await waitFor(() => expect(fetch).toHaveBeenCalled());
    unmount();
    expect(vi.mocked(fetch).mock.calls[0]![1]!.signal!.aborted).toBe(true);
    finish(new Response(new Uint8Array([1])));
    await new Promise(resolve => setTimeout(resolve, 0));
    expect(mountStlScene).not.toHaveBeenCalled();
  });

  it('says so when the file cannot be downloaded', async () => {
    vi.stubGlobal('fetch', vi.fn(() => Promise.resolve(new Response('', { status: 404 }))));
    render(<StlViewer fileId={asFileId(7)} name="bin.stl" />);
    expect((await screen.findByRole('alert')).textContent).toContain('download failed (404)');
    expect(mountStlScene).not.toHaveBeenCalled();
  });

  it('says so when the file cannot be drawn', async () => {
    vi.mocked(mountStlScene).mockImplementation(() => { throw new Error('No triangles in this file'); });
    render(<StlViewer fileId={asFileId(7)} name="bin.stl" />);
    await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('No triangles'));
  });
});
