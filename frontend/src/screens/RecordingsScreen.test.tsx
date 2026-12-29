import { describe, it, expect, vi, beforeEach, afterEach, type MockInstance } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { RecordingsScreen } from './RecordingsScreen';
import { dayLabel, flatten, groupItems } from './recordingsModel';
import { stubFetch, Reply } from '../test/fetchStub';
import { thumbSrcs } from '../test/printerThumbs';
import { asPrinterId } from '../api/ids';

const rec = (over: object) => ({
  id: 'x', name: 'x.mp4', size: 2048, created_at: '2026-12-01T10:00:00+00:00', status: 'ready', has_thumbnail: true,
  print_name: null, print_seconds: null, ...over,
});

const ATLAS = {
  printer_id: 1, printer_name: 'Atlas', error: null, unavailable: null, can_delete: true,
  recordings: [
    rec({ id: 'dir/benchy é.mp4', name: 'benchy é.mp4', print_name: 'Benchy.gcode', print_seconds: 5280, created_at: '2026-12-03T09:00:00+00:00' }),
    rec({ id: 'busy', name: 'busy.mp4', status: 'processing', has_thumbnail: false, created_at: '2026-12-04T09:00:00+00:00' }),
  ],
};
const BOLT = {
  printer_id: 2, printer_name: 'Bolt', error: null, unavailable: null, can_delete: false,
  recordings: [rec({ id: 'task-1', name: 'Cube.mp4', size: null, created_at: '2026-12-02T09:00:00+00:00' })],
};
const KLIPPY = { printer_id: 3, printer_name: 'Klippy', error: null, unavailable: 'No timelapse storage', can_delete: true, recordings: [] };
const DOWN = { printer_id: 4, printer_name: 'Down', error: 'Printer not connected', unavailable: null, can_delete: false, recordings: [] };
const ALL = 'GET /api/v1/printers/recordings/all';

let confirm: MockInstance<(message?: string) => boolean>;
beforeEach(() => {
  confirm = vi.spyOn(window, 'confirm').mockReturnValue(true);
  localStorage.clear();
  vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue(undefined);      // jsdom has no media pipeline
});
afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });

describe('RecordingsScreen', () => {
  it('shows every printer’s recordings newest first, with notes for printers that have none to give', async () => {
    stubFetch({ [ALL]: { printers: [ATLAS, BOLT, KLIPPY, DOWN] } });
    render(<RecordingsScreen />);

    const cards = await screen.findAllByTestId('rec-card');
    expect(cards.map(c => within(c).getByTitle(/\.mp4$/).textContent)).toEqual(['busy', 'Benchy', 'Cube']);
    expect(within(cards[0]!).getByTestId('rec-processing')).toBeTruthy();
    expect(within(cards[1]!).getByText('1h 28m')).toBeTruthy();                  // how long the print ran
    const notes = screen.getByTestId('rec-notes');
    expect(notes.textContent).toContain('Klippy: No timelapse storage');
    expect(notes.textContent).toContain('Down: Printer not connected');
    expect(screen.getByRole('button', { name: 'All · 3' })).toBeTruthy();
    expect(thumbSrcs(screen.getByRole('group', { name: 'Printer' }))[0]).toBe('/api/v1/printers/1/image');
  });

  it('links download and thumbnails to the proxy with the id encoded, and offers delete only where the printer can', async () => {
    stubFetch({ [ALL]: { printers: [ATLAS, BOLT] } });
    const { container } = render(<RecordingsScreen />);
    await screen.findAllByTestId('rec-card');

    const dl = screen.getByRole('link', { name: 'Download benchy é.mp4' });
    expect(dl.getAttribute('href')).toBe('/api/v1/printers/1/recordings/content?recording_id=dir%2Fbenchy%20%C3%A9.mp4&download=true');
    expect(dl.getAttribute('download')).toBe('benchy é.mp4');
    const thumbs = [...container.querySelectorAll('.rec-thumb img')].map(i => i.getAttribute('src'));
    expect(thumbs).toEqual(['/api/v1/printers/1/recordings/thumbnail?recording_id=dir%2Fbenchy%20%C3%A9.mp4',
                            '/api/v1/printers/2/recordings/thumbnail?recording_id=task-1']);
    expect(screen.queryByRole('link', { name: 'Download busy.mp4' })).toBeNull();          // not ready: nothing to download
    expect(screen.getByRole('button', { name: 'Delete busy.mp4' })).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Delete Cube.mp4' })).toBeNull();          // Bolt's plugin can't delete
  });

  it('plays a recording in the player, steps to the next ready one and closes on Escape', async () => {
    stubFetch({ [ALL]: { printers: [ATLAS, BOLT] } });
    render(<RecordingsScreen />);
    await userEvent.click(await screen.findByRole('button', { name: 'Play benchy é.mp4' }));

    const dialog = screen.getByRole('dialog', { name: 'Recording benchy é.mp4' });
    const video = within(dialog).getByTestId<HTMLVideoElement>('rec-video');
    expect(video.getAttribute('src')).toBe('/api/v1/printers/1/recordings/content?recording_id=dir%2Fbenchy%20%C3%A9.mp4');
    expect(within(dialog).getByText('1 / 2')).toBeTruthy();                            // the processing one is skipped
    expect(screen.getByRole<HTMLButtonElement>('button', { name: 'busy.mp4 (processing)' }).disabled).toBe(true);

    await userEvent.click(within(dialog).getByRole('button', { name: '2×' }));
    expect(video.playbackRate).toBe(2);

    await act(async () => {});
    fireEvent.keyDown(window, { key: 'ArrowRight' });
    expect(screen.getByRole('dialog', { name: 'Recording Cube.mp4' })).toBeTruthy();
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('auto-advances to the next recording when one ends, unless switched off', async () => {
    stubFetch({ [ALL]: { printers: [ATLAS, BOLT] } });
    render(<RecordingsScreen />);
    await userEvent.click(await screen.findByRole('button', { name: 'Play benchy é.mp4' }));

    fireEvent.ended(screen.getByTestId('rec-video'));
    expect(screen.getByRole('dialog', { name: 'Recording Cube.mp4' })).toBeTruthy();
    expect(screen.getByTestId<HTMLVideoElement>('rec-video').loop).toBe(true);            // the last one loops

    await userEvent.click(screen.getByRole('button', { name: 'Newer recording' }));
    await userEvent.click(screen.getByRole('button', { name: 'Auto-advance' }));
    expect(localStorage.getItem('themis.recordings.autoAdvance')).toBe('off');
    fireEvent.ended(screen.getByTestId('rec-video'));
    expect(screen.getByRole('dialog', { name: 'Recording benchy é.mp4' })).toBeTruthy();
  });

  it('offers a download when the browser cannot play the file', async () => {
    stubFetch({ [ALL]: { printers: [BOLT] } });
    render(<RecordingsScreen />);
    await userEvent.click(await screen.findByRole('button', { name: 'Play Cube.mp4' }));
    fireEvent.error(screen.getByTestId('rec-video'));
    expect(screen.getByRole('alert').textContent).toContain("can't play this file");
    expect(screen.getByRole('link', { name: /Download it instead/ }).getAttribute('href')).toContain('download=true');
  });

  it('filters by printer and by name', async () => {
    stubFetch({ [ALL]: { printers: [ATLAS, BOLT] } });
    render(<RecordingsScreen />);
    await screen.findAllByTestId('rec-card');

    await userEvent.click(screen.getByRole('button', { name: 'Bolt · 1' }));
    expect(screen.getAllByTestId('rec-card')).toHaveLength(1);
    await userEvent.click(screen.getByRole('button', { name: 'All · 3' }));
    await userEvent.type(screen.getByLabelText('Filter recordings'), 'bench');
    expect(screen.getAllByTestId('rec-card')).toHaveLength(1);
    await userEvent.type(screen.getByLabelText('Filter recordings'), 'zzz');
    expect(screen.getByTestId('recordings-none').textContent).toContain('Nothing matches');
  });

  it('deletes after confirming and drops the card; a refusal is shown and the card stays', async () => {
    const api = stubFetch({
      [ALL]: { printers: [ATLAS] },
      'DELETE /api/v1/printers/1/recordings?recording_id=dir%2Fbenchy%20%C3%A9.mp4': { ok: true },
      'DELETE /api/v1/printers/1/recordings?recording_id=busy': new Reply(502, { detail: 'Printer rejected the command' }),
    });
    render(<RecordingsScreen />);
    await userEvent.click(await screen.findByRole('button', { name: 'Delete benchy é.mp4' }));
    expect(confirm).toHaveBeenCalledWith(expect.stringContaining('from Atlas'));
    expect(await screen.findByRole('status')).toHaveProperty('textContent', 'Deleted benchy é.mp4 from Atlas');
    expect(screen.getAllByTestId('rec-card')).toHaveLength(1);
    expect(api.calls.filter(c => c.method === 'DELETE')).toHaveLength(1);

    await userEvent.click(screen.getByRole('button', { name: 'Delete busy.mp4' }));
    expect((await screen.findByRole('alert')).textContent).toContain('Printer rejected the command');
    expect(screen.getAllByTestId('rec-card')).toHaveLength(1);

    confirm.mockReturnValue(false);
    await userEvent.click(screen.getByRole('button', { name: 'Delete busy.mp4' }));
    expect(api.calls.filter(c => c.method === 'DELETE')).toHaveLength(2);           // a declined confirm sends nothing
  });

  it('remembers list view and grouping', async () => {
    stubFetch({ [ALL]: { printers: [ATLAS, BOLT] } });
    const { unmount } = render(<RecordingsScreen />);
    await screen.findAllByTestId('rec-card');
    await userEvent.click(screen.getByRole('button', { name: 'List view' }));
    await userEvent.selectOptions(screen.getByLabelText('Group recordings'), 'printer');
    expect(screen.getAllByTestId('rec-row')).toHaveLength(3);
    expect(screen.getAllByRole('heading').map(h => h.textContent)).toEqual(['Atlas', 'Bolt']);
    unmount();

    render(<RecordingsScreen />);
    expect(await screen.findAllByTestId('rec-row')).toHaveLength(3);
    expect(screen.getByLabelText<HTMLSelectElement>('Group recordings').value).toBe('printer');
  });

  it('says when no printer serves recordings', async () => {
    stubFetch({ [ALL]: { printers: [] } });
    render(<RecordingsScreen />);
    expect((await screen.findByTestId('recordings-empty')).textContent).toContain('No printer can serve recordings');
  });
});

describe('recording helpers', () => {
  const now = new Date(2026, 11, 14, 15, 0);
  it('labels days relative to today', () => {
    expect(dayLabel(new Date(2026, 11, 14, 1, 0).toISOString(), now)).toBe('Today');
    expect(dayLabel(new Date(2026, 11, 13, 23, 0).toISOString(), now)).toBe('Yesterday');
    expect(dayLabel(new Date(2026, 11, 11, 9, 0).toISOString(), now)).toMatch(/Dec/);
    expect(dayLabel(new Date(2025, 0, 2).toISOString(), now)).toMatch(/2025/);
    expect(dayLabel(null, now)).toBe('Undated');
    expect(dayLabel('garbage', now)).toBe('Undated');
  });

  it('flattens newest first and groups without reordering', () => {
    const items = flatten([ATLAS, BOLT] as never);
    expect(items.map(i => i.rec.id)).toEqual(['busy', 'dir/benchy é.mp4', 'task-1']);
    expect(items[2]!.printerId).toBe(asPrinterId(2));
    expect(groupItems(items, 'none')).toHaveLength(1);
    expect(groupItems(items, 'printer').map(g => [g.label, g.items.map(x => x.index)])).toEqual([['Atlas', [0, 1]], ['Bolt', [2]]]);
    expect(groupItems([], 'none')).toEqual([]);
  });

  it('keeps playing the same recording when the list behind the player changes, and hands focus back on close', async () => {
    stubFetch({ [ALL]: { printers: [ATLAS, BOLT] } });
    render(<RecordingsScreen />);
    const opener = await screen.findByRole('button', { name: 'Play Cube.mp4' });
    opener.focus();
    await userEvent.click(opener);
    const dialog = screen.getByRole('dialog', { name: 'Recording Cube.mp4' });
    expect(dialog.contains(document.activeElement)).toBe(true);                  // focus moved into the player

    fireEvent.change(screen.getByLabelText('Filter recordings'), { target: { value: 'cube' } });   // Benchy drops out above it
    expect(screen.getByRole('dialog', { name: 'Recording Cube.mp4' })).toBeTruthy();

    await userEvent.keyboard('{Escape}');
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Play Cube.mp4' }));
  });

  it('shows every printer again when a refresh drops the one being filtered on', async () => {
    let printers = [ATLAS, BOLT];
    stubFetch({ [ALL]: () => ({ printers }) });
    render(<RecordingsScreen />);
    await userEvent.click(await screen.findByRole('button', { name: 'Bolt · 1' }));
    expect((await screen.findAllByTestId('rec-card')).length).toBe(1);
    printers = [ATLAS];
    await userEvent.click(screen.getByRole('button', { name: /Refresh/ }));
    await waitFor(() => expect(screen.getAllByTestId('rec-card').length).toBe(2));   // Atlas's two, not an empty page
    expect(screen.queryByText(/No recordings match/)).toBeNull();
  });

  it('keeps Tab inside the player', async () => {
    stubFetch({ [ALL]: { printers: [ATLAS, BOLT] } });
    render(<RecordingsScreen />);
    await userEvent.click(await screen.findByRole('button', { name: 'Play Cube.mp4' }));
    const dialog = screen.getByRole('dialog');
    const download = within(dialog).getByRole('link', { name: /^Download$/ });
    download.focus();
    await userEvent.tab();
    expect(document.activeElement).toBe(within(dialog).getByRole('button', { name: 'Close' }));   // wrapped to the first
    await userEvent.tab({ shift: true });
    expect(document.activeElement).toBe(download);                                                // and back to the last
  });
});
