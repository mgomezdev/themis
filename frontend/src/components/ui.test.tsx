import { afterEach, describe, it, expect, vi } from 'vitest';
import { act, render, screen, fireEvent, waitFor } from '@testing-library/react';
import { StatusPill, Progress, Card, Empty, Kv, VideoTile, PrinterImage, PrinterThumb, Swatch, ResyncButton, ListState, LoadError, ConfirmButton } from './ui';
import { Icons } from './icons';

describe('StatusPill', () => {
  it.each(['claiming', 'slicing', 'uploading'] as const)('shows %s in the info tone, not the warn-identical accent tone', (status) => {
    const { container } = render(<StatusPill status={status} />);
    const pill = container.querySelector('.pill')!;
    expect(pill.classList.contains('info')).toBe(true);
    expect(pill.classList.contains('accent')).toBe(false);
  });
  it('renders printing status', () => {
    render(<StatusPill status="printing" />);
    expect(screen.getByText('Printing')).toBeTruthy();
  });
  it('renders custom label', () => {
    render(<StatusPill status="queued" label="Custom" />);
    expect(screen.getByText('Custom')).toBeTruthy();
  });
});

describe('Progress', () => {
  const bar = (c: HTMLElement) => c.querySelector('.bar') as HTMLElement;
  const width = (c: HTMLElement) => bar(c).style.getPropertyValue('--p');

  it('fills the bar to the given percentage', () => {
    const { container } = render(<Progress value={50} />);
    expect(width(container)).toBe('50%');
  });

  it('is empty by default and clamps out-of-range values to 0-100%', () => {
    expect(width(render(<Progress />).container)).toBe('0%');
    expect(width(render(<Progress value={150} />).container)).toBe('100%');
    expect(width(render(<Progress value={-20} />).container)).toBe('0%');
  });

  it('adds the warn / err / large modifiers, and none for other tones', () => {
    const cls = (ui: React.ReactElement) => (render(ui).container.querySelector('.progress') as HTMLElement).className.split(/\s+/).filter(Boolean);
    expect(cls(<Progress value={1} />)).toEqual(['progress']);
    expect(cls(<Progress value={1} tone="warn" />)).toEqual(['progress', 'warn']);
    expect(cls(<Progress value={1} tone="err" />)).toEqual(['progress', 'err']);
    expect(cls(<Progress value={1} large />)).toEqual(['progress', 'lg']);
    expect(cls(<Progress value={1} tone="ok" />)).toEqual(['progress']);       // "ok" is not a styled tone (callers pass it anyway)
  });
});

describe('Kv', () => {
  it('renders key and value', () => {
    render(<Kv k="Due" v={<span>2026-05-28</span>} />);
    expect(screen.getByText('DUE')).toBeTruthy();
    expect(screen.getByText('2026-05-28')).toBeTruthy();
  });
});

describe('Card', () => {
  it('renders children', () => {
    render(<Card>hello</Card>);
    expect(screen.getByText('hello')).toBeTruthy();
  });
});

describe('Empty', () => {
  it('renders title and sub', () => {
    render(<Empty title="No files" sub="Try again" icon={Icons.files} />);
    expect(screen.getByText('No files')).toBeTruthy();
    expect(screen.getByText('Try again')).toBeTruthy();
  });
});

describe('VideoTile', () => {
  it('renders img with snapshot URL when printerId is set and live is true', () => {
    render(<VideoTile live={true} printerId="42" />);
    const img = document.querySelector('img');
    expect(img).toBeTruthy();
    expect(img!.getAttribute('src')).toContain('/api/v1/printers/42/snapshot');
  });

  it('does not render img when live is false even with printerId', () => {
    render(<VideoTile live={false} printerId="42" />);
    expect(document.querySelector('img')).toBeNull();
  });

  it('does not render img when printerId is absent', () => {
    render(<VideoTile live={true} />);
    expect(document.querySelector('img')).toBeNull();
  });

  it('retries a failed first snapshot and retains the last frame until its replacement loads', () => {
    vi.useFakeTimers();
    try {
      const { container } = render(<VideoTile printerId="42" intervalMs={100} />);
      const frame = (tick: number) => container.querySelector<HTMLImageElement>(`img[src*="t=${tick}"]`)!;
      fireEvent.error(frame(0));
      expect(frame(0)).toBeNull();
      act(() => { vi.advanceTimersByTime(100); });
      const recovered = frame(1);
      expect(recovered.style.visibility).toBe('hidden');
      act(() => { vi.advanceTimersByTime(500); });
      expect(frame(2)).toBeNull();
      fireEvent.load(recovered);
      expect(frame(1)).toBe(recovered);
      expect(recovered.style.visibility).toBe('');
      act(() => { vi.advanceTimersByTime(100); });
      fireEvent.error(frame(2));
      expect(frame(1)).toBe(recovered);
      act(() => { vi.advanceTimersByTime(100); });
      fireEvent.load(frame(3));
      expect(frame(1)).toBeNull();
      expect(frame(3).style.visibility).toBe('');
    } finally {
      vi.useRealTimers();
    }
  });

  it('falls back to snapshots if the stream fails and tries live again when reopened', () => {
    const { container, rerender } = render(<VideoTile printerId="42" stream />);
    const image = () => container.querySelector('img')!;
    expect(image().getAttribute('src')).toContain('/42/camera');
    fireEvent.error(image());
    expect(image().getAttribute('src')).toContain('/42/snapshot');
    expect(image()).not.toHaveAttribute('data-live-camera');
    rerender(<VideoTile printerId="42" stream live={false} />);
    rerender(<VideoTile printerId="42" stream />);
    expect(image().getAttribute('src')).toContain('/42/camera');
  });

  it('leaves idle cameras alone when idle polling is disabled', () => {
    const { container } = render(<VideoTile printerId="42" status="idle" stream noSnapshotsWhileIdle />);
    expect(container.querySelector('img')).toBeNull();
  });
});

describe('PrinterImage', () => {
  it('falls back to the printer icon when the image fails, and shows a new printer\'s image again', () => {
    const { container, rerender } = render(<PrinterImage printerId="1" />);
    fireEvent.error(container.querySelector('img')!);
    expect(screen.getByTestId('printer-image-fallback')).toBeInTheDocument();

    rerender(<PrinterImage printerId="1" />);                       // a re-render keeps the fallback
    expect(screen.getByTestId('printer-image-fallback')).toBeInTheDocument();

    rerender(<PrinterImage printerId="2" />);                       // another printer gets its own image
    expect(screen.queryByTestId('printer-image-fallback')).toBeNull();
    expect(container.querySelector('img')!.getAttribute('src')).toContain('/api/v1/printers/2/image');
  });

  it('PrinterThumb shows a generic icon when the model has no picture', () => {
    render(<PrinterThumb printerId={7} />);
    const thumb = screen.getByTestId('printer-thumb');
    expect(thumb.querySelector('img')!.getAttribute('src')).toBe('/api/v1/printers/7/image');
    fireEvent.error(thumb.querySelector('img')!);
    expect(thumb.querySelector('img')).toBeNull();
    expect(thumb.querySelector('svg')).not.toBeNull();
  });

  describe('animation', () => {
    afterEach(() => { vi.unstubAllGlobals(); });
    const src = (c: HTMLElement) => c.querySelector('img')!.getAttribute('src');

    it('asks for the moving picture only while printing', () => {
      const { container, rerender } = render(<PrinterImage printerId="1" printing />);
      expect(src(container)).toBe('/api/v1/printers/1/image?animated=true');
      rerender(<PrinterImage printerId="1" printing={false} />);
      expect(src(container)).toBe('/api/v1/printers/1/image');
    });

    it('tries the still again after the animation failed', () => {
      const { container, rerender } = render(<PrinterImage printerId="1" printing />);
      fireEvent.error(container.querySelector('img')!);
      expect(screen.getByTestId('printer-image-fallback')).toBeInTheDocument();
      rerender(<PrinterImage printerId="1" printing={false} />);
      expect(src(container)).toBe('/api/v1/printers/1/image');
    });

    it('keeps the still while printing when the browser asks for reduced motion', () => {
      vi.stubGlobal('matchMedia', (query: string) => ({
        matches: query === '(prefers-reduced-motion: reduce)', addEventListener: () => {}, removeEventListener: () => {},
      }));
      const { container } = render(<PrinterImage printerId="1" printing />);
      expect(src(container)).toBe('/api/v1/printers/1/image');
    });
  });
});

describe('Swatch (BIZ-311 color kinds)', () => {
  const chip = (color: string | null) => render(<Swatch color={color} />).container.querySelector('.swatch') as HTMLElement;

  it('fills one hex, stripes a multi-color, blends a gradient', () => {
    expect(chip('ff0000').style.getPropertyValue('--c')).toBe('#ff0000');
    const multi = chip('#FF0000,#0000FF');
    expect(multi.dataset.colorKind).toBe('multi');
    expect(multi.style.getPropertyValue('--c')).toBe('linear-gradient(90deg, #ff0000 0% 50%, #0000ff 50% 100%)');
    expect(chip('#FF0000>#0000FF').style.getPropertyValue('--c')).toBe('linear-gradient(90deg, #ff0000, #0000ff)');
  });

  it('keeps a named color neutral and puts the name in its title', () => {
    const named = chip('Silk Gold');
    expect(named.style.getPropertyValue('--c')).toBe('');
    expect(named.title).toBe('Silk Gold');
  });
});

describe('ResyncButton', () => {
  it('asks every resource to refetch and acknowledges the click', async () => {
    const heard = vi.fn();
    window.addEventListener('themis:resync', heard);
    render(<ResyncButton />);
    const btn = screen.getByRole('button', { name: /Resync/ });
    fireEvent.click(btn);
    expect(heard).toHaveBeenCalledTimes(1);
    expect(btn).toBeDisabled();
    await waitFor(() => expect(btn).not.toBeDisabled());
    window.removeEventListener('themis:resync', heard);
  });
});

describe('ListState / LoadError', () => {
  it('shows loading, nothing, or the empty node by status', () => {
    const { rerender } = render(<ListState status="loading" what="jobs" empty={<p>none</p>} />);
    expect(screen.getByRole('status')).toHaveTextContent('Loading jobs');
    rerender(<ListState status="error" what="jobs" empty={<p>none</p>} />);
    expect(screen.queryByText('none')).toBeNull();
    expect(screen.queryByRole('status')).toBeNull();
    rerender(<ListState status="ready" what="jobs" empty={<p>none</p>} />);
    expect(screen.getByText('none')).toBeInTheDocument();
  });

  it('LoadError names what failed and retries', () => {
    const retry = vi.fn();
    render(<LoadError what="orders" error="HTTP 500" onRetry={retry} />);
    expect(screen.getByRole('alert')).toHaveTextContent("Couldn't load orders. HTTP 500");
    fireEvent.click(screen.getByRole('button', { name: /Retry/ }));
    expect(retry).toHaveBeenCalledTimes(1);
  });
});

describe('ConfirmButton', () => {
  function setup() {
    const onConfirm = vi.fn();
    const parentClick = vi.fn();
    render(<div onClick={parentClick}><ConfirmButton prompt="Delete order #3?" ariaLabel="Delete order" onConfirm={onConfirm}>x</ConfirmButton></div>);
    return { onConfirm, parentClick, trigger: screen.getByRole('button', { name: 'Delete order' }) };
  }

  it('asks first: the first click only shows the prompt, with focus on Keep, and never reaches a clickable parent', () => {
    const { onConfirm, parentClick, trigger } = setup();
    fireEvent.click(trigger);
    expect(onConfirm).not.toHaveBeenCalled();
    expect(screen.getByRole('group', { name: 'Delete order #3?' })).toBeTruthy();
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Keep' }));
    fireEvent.click(screen.getByRole('group'));
    expect(parentClick).not.toHaveBeenCalled();
  });

  it('confirms once on Delete and returns focus to the trigger', () => {
    const { onConfirm, parentClick, trigger } = setup();
    fireEvent.click(trigger);
    fireEvent.click(screen.getByRole('button', { name: 'Delete' }));
    expect(onConfirm).toHaveBeenCalledTimes(1);
    expect(parentClick).not.toHaveBeenCalled();
    expect(screen.queryByRole('group')).toBeNull();
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Delete order' }));
  });

  it('Escape and Keep back out without confirming and return focus', () => {
    const { onConfirm, trigger } = setup();
    fireEvent.click(trigger);
    fireEvent.keyDown(screen.getByRole('group'), { key: 'Escape' });
    expect(screen.queryByRole('group')).toBeNull();
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Delete order' }));
    fireEvent.click(screen.getByRole('button', { name: 'Delete order' }));
    fireEvent.click(screen.getByRole('button', { name: 'Keep' }));
    expect(onConfirm).not.toHaveBeenCalled();
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Delete order' }));
  });
});
